"""Tests for article history through the storage, the REST API and the MCP tools."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from wikiknowledge.api.articles import router as articles_router
from wikiknowledge.api.history import router as history_router
from wikiknowledge.core.graph import KnowledgeGraph
from wikiknowledge.core.index import KnowledgeIndex
from wikiknowledge.core.plugins.manager import SourceManager
from wikiknowledge.mcp_server import create_mcp_server
from wikiknowledge.storage.markdown_backend import MarkdownStorageBackend
from wikiknowledge.storage.sqlite_backend import SqliteStorageBackend

HISTORY_TOOLS = {
    "get_article_history", "get_article_revision", "list_deleted_articles", "restore_article",
}


def _setup(storage, folder):
    index = KnowledgeIndex()
    app = FastAPI()
    app.include_router(history_router, prefix="/api")
    app.include_router(articles_router, prefix="/api")
    app.state.storage, app.state.index = storage, index
    app.state.source_manager = SourceManager(folder)
    mcp = create_mcp_server(storage, index, KnowledgeGraph(index), app.state.source_manager, "agent")
    return TestClient(app), mcp


@pytest.fixture
async def kb(tmp_path):
    storage = SqliteStorageBackend(tmp_path)
    await storage.initialize()
    client, mcp = _setup(storage, tmp_path)

    async def call(name, **args):
        result = await mcp.call_tool(name, args)
        return (result[0] if isinstance(result, tuple) else result)[0].text

    yield client, call
    storage.close()


def _create(client, article_id="a", **fields):
    body = {"id": article_id, "title": "One", "content": "first\nline", "tags": ["x"], **fields}
    assert client.post("/api/articles", json=body).status_code == 201


async def test_rest_history_diff_and_restore(kb):
    client, _ = kb
    _create(client)
    client.put("/api/articles/a", json={"title": "Two", "content": "second\nline", "tags": []})
    client.put("/api/articles/a", json={"type": "category"})
    client.post("/api/articles/a/move", json={"new_id": "b"})

    history = client.get("/api/articles/b/history").json()
    assert [(r["revision"], r["operation"], r["article_id"], r["author"]) for r in history] == [
        (4, "rename", "b", "web"), (3, "update", "a", "web"),
        (2, "update", "a", "web"), (1, "create", "a", "web"),
    ]
    old = client.get("/api/articles/b/history/1").json()
    assert (old["title"], old["content"], old["tags"]) == ("One", "first\nline", ["x"])

    diff = client.get("/api/articles/b/history/2/diff").json()["diff"].splitlines()
    assert {"-title: One", "+title: Two", "-first", "+second", " line"} <= set(diff)
    assert not any("modified" in line for line in diff)
    current = client.get("/api/articles/b/history/2/diff?against=current").json()["diff"]
    assert "+id: b" in current and "+type: category" in current and "second" not in current.split("@@")[0]
    assert client.get("/api/articles/b/history/4/diff?against=current").json() == {"diff": ""}
    assert "+first" in client.get("/api/articles/b/history/1/diff").json()["diff"]

    stale = {"base_modified": old["modified"]}
    assert client.post("/api/articles/b/history/1/restore", json=stale).status_code == 409
    assert client.post("/api/articles/b/history/1/restore", json={}).status_code == 200
    now = client.get("/api/articles/b").json()
    assert (now["id"], now["title"], now["type"], now["content"], now["tags"]) == (
        "b", "One", "leaf", "first\nline", ["x"],
    )
    assert len(client.get("/api/articles/b/history").json()) == 5
    assert [a["id"] for a in client.get("/api/articles?tag=x").json()] == ["b"]

    for path in ("nope/history", "b/history/99", "b/history/0", "b/history/99/diff"):
        assert client.get(f"/api/articles/{path}").status_code == 404


async def test_rest_deleted_articles(kb):
    client, _ = kb
    _create(client, title="Old", content="[[target]]")
    client.delete("/api/articles/a")
    _create(client, title="New")

    [deleted] = client.get("/api/deleted-articles").json()
    assert (deleted["id"], deleted["title"], deleted["author"]) == ("a", "Old", "web")
    restore = f"/api/deleted-articles/{deleted['key']}/restore"
    assert client.post(restore).status_code == 409  # the ID is in use again
    assert client.get("/api/articles/a").json()["title"] == "New"

    client.delete("/api/articles/a")
    assert client.post(restore).status_code == 200
    assert client.get("/api/articles/a").json()["title"] == "Old"
    assert [b["source_id"] for b in client.get("/api/articles/target/backlinks").json()] == ["a"]
    operations = [r["operation"] for r in client.get("/api/articles/a/history").json()]
    assert operations == ["restore", "delete", "create"]
    assert [d["title"] for d in client.get("/api/deleted-articles").json()] == ["New"]
    assert client.post(restore).status_code == 404
    assert client.post("/api/deleted-articles/nope/restore").status_code == 404


async def test_mcp_history_tools(kb):
    client, call = kb
    _create(client)
    await call("update_article", article_id="a", content="second\nline")
    history = await call("get_article_history", article_id="a", limit=1)
    assert "2 revision(s)" in history and "- 2: update by agent" in history and "1 older" in history
    assert "revision: 1" in await call("get_article_revision", article_id="a", revision=1)
    assert "-first\n+second" in await call("get_article_revision", article_id="a", revision=2, diff="previous")
    assert await call("get_article_revision", article_id="a", revision=2, diff="current") == "No changes."
    assert "no revision 9" in await call("get_article_revision", article_id="a", revision=9)

    assert "Restored" in await call("restore_article", article_id="a", revision=1)
    assert "first" in await call("get_article", article_id="a")
    assert "No deleted article" in await call("restore_article", article_id="a")
    await call("delete_article", article_id="a")
    assert '- a: "One" deleted by agent' in await call("list_deleted_articles")
    assert "Brought back" in await call("restore_article", article_id="a")
    assert "first" in await call("get_article", article_id="a")


async def test_markdown_kb_offers_no_history(tmp_path):
    client, mcp = _setup(MarkdownStorageBackend(tmp_path), tmp_path)
    _create(client)
    assert client.get("/api/capabilities").json() == {"history": False}
    assert client.get("/api/articles/a/history").status_code == 501
    assert client.get("/api/deleted-articles").status_code == 501
    assert not HISTORY_TOOLS & {tool.name for tool in await mcp.list_tools()}


async def test_sqlite_kb_offers_history(kb, tmp_path):
    client, _ = kb
    assert client.get("/api/capabilities").json() == {"history": True}


async def test_stdio_server_offers_history_before_a_kb_is_open(tmp_path):
    from wikiknowledge.tools.mcp_stdio import create_stdio_mcp_server

    mcp, _ = create_stdio_mcp_server(config_path=tmp_path / "config.json")
    assert HISTORY_TOOLS <= {tool.name for tool in await mcp.list_tools()}
    await mcp.call_tool("init_kb", {"path": str(tmp_path / "kb")})
    result = await mcp.call_tool("get_article_history", {"article_id": "overview"})
    assert "keeps no history" in str(result)
