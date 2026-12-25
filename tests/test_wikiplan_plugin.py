"""
Unit tests for WikiPlanPlugin and for keeping plan items apart from articles.

Run with: uv run pytest tests/ -v
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from wikiknowledge.api.sources import router as sources_router
from wikiknowledge.core.article_content import collect_article_texts, read_article
from wikiknowledge.core.graph import KnowledgeGraph
from wikiknowledge.core.index import KnowledgeIndex, rebuild_full_index
from wikiknowledge.core.plugins.manager import SourceManager
from wikiknowledge.mcp_server import create_mcp_server
from wikiknowledge.storage.markdown_backend import MarkdownStorageBackend


def write_item(plan: Path, ref: str, text: str = "", **fields) -> None:
    head = "\n".join(f"{k}: {json.dumps(v)}" for k, v in ({"id": ref, "kind": "task", "status": "open"} | fields).items())
    (plan / "items" / f"{ref}.md").write_text(f"---\n{head}\n---\n\n{text}\n", encoding="utf-8")


@pytest.fixture
def plan(tmp_path: Path) -> Path:
    plan = tmp_path / "plans"
    (plan / "items").mkdir(parents=True)
    (plan / "plan.yaml").write_text("name: Demo\nprefix: DP\n", encoding="utf-8")
    write_item(plan, "DP-1", "All about [[login]].\n\n<!-- ai:start -->\nStart with [[DP-3]].\n<!-- ai:end -->",
               kind="feature", title="Login")
    write_item(plan, "DP-2", "Not `[[login]]`, but [[DP-1|the feature]] and [[future]].", title="Second", parent="DP-1", position=2,
               acceptance="It [[login|works]]", depends_on=[{"item": "DP-3", "type": "FS"}])
    write_item(plan, "DP-3", "", title="First | one", parent="DP-1", position=1, status="done")
    return plan


@pytest.fixture
async def kb(tmp_path: Path, plan: Path):
    """(storage, index, source_manager) of a KB with one article and a connected plan."""
    root = tmp_path / "kb"
    for name in ("articles", "categories"):
        (root / name).mkdir(parents=True)
    (root / "articles" / "login.md").write_text(
        "---\nid: login\ntitle: Login\ntype: leaf\ntags: []\ncategories: []\n---\n\nNext: [[src:plan/DP-1]]. Gone: [[src:plan/DP-9]].\n",
        encoding="utf-8",
    )
    (root / "sources.json").write_text(json.dumps({"sources": {"plan": {
        "type": "wikiplan", "default_path": "../plans", "url": "http://localhost:8100/", "knowledge_bases": {"default": "self"},
    }}}), encoding="utf-8")
    storage, index, sources = MarkdownStorageBackend(root), KnowledgeIndex(), SourceManager(root)
    await storage.initialize()
    await sources.initialize()
    await rebuild_full_index(index, storage, sources)
    return storage, index, sources


async def test_an_item_reads_like_an_article(kb):
    storage, index, sources = kb
    feature = await read_article("src:plan/DP-1", storage, index, sources)
    assert feature.title == "DP-1 Login"
    assert "**Feature** · Open" in feature.content
    assert "It does not describe how things are now" in feature.content
    assert "<!-- human:start -->\n\nAll about [[login]].\n\n<!-- human:end -->" in feature.content
    assert "<!-- ai:start -->\n\nStart with [[src:plan/DP-3|DP-3 First   one]].\n\n<!-- ai:end -->" in feature.content
    # Children in plan order, not by ID
    contains = feature.content.split("## Contains")[1]
    assert contains.index("DP-3") < contains.index("DP-2")
    assert "(http://localhost:8100/#/item/DP-1)" in feature.content

    task = (await read_article("src:plan/DP-2", storage, index, sources)).content
    assert "Not `[[login]]`, but [[src:plan/DP-1|the feature]]" in task
    assert "## Done when" in task
    assert "## Waits for\n\n- [[src:plan/DP-3|DP-3 First   one]] (done)" in task
    assert "planned work" not in (await read_article("src:plan/DP-3", storage, index, sources)).content


async def test_items_are_linked_but_are_not_knowledge(kb):
    storage, index, sources = kb
    assert list(index._all_meta) == ["login"]
    assert [meta.id for meta, _ in await collect_article_texts(storage, index, sources)] == ["login"]
    assert [n["id"] for n in KnowledgeGraph(index).get_full_graph()["nodes"]] == ["login"]
    assert [l.target_id for l in index.get_broken_links()] == ["src:plan/DP-9"]
    assert [m.id for m in index.planned_here("login")] == ["src:plan/DP-1", "src:plan/DP-2"]
    assert index.what_links_here("login") == []
    assert index.get_orphans() == set()


async def test_changes_of_the_plan_arrive_without_a_rescan(kb, plan):
    storage, index, sources = kb
    write_item(plan, "DP-1", "Nothing now", title="Login page", status="done")
    write_item(plan, "DP-4", "See [[login]]", title="New one")
    assert (await read_article("src:plan/DP-4", storage, index, sources)).title == "DP-4 New one"
    assert index.get_meta("src:plan/DP-1").status == "done"
    assert [m.id for m in index.planned_here("login")] == ["src:plan/DP-2", "src:plan/DP-4"]

    (plan / "items" / "DP-4.md").unlink()
    with pytest.raises(KeyError):
        await read_article("src:plan/DP-4", storage, index, sources)


async def test_a_damaged_item_is_skipped(kb, plan):
    storage, index, sources = kb
    (plan / "items" / "DP-2.md").write_text("---\n<<<<<<< HEAD\ntitle: [a\n---\n", encoding="utf-8")
    await sources.refresh_plans(index)
    assert set(index.plan_items) == {"src:plan/DP-1", "src:plan/DP-3"}

    (plan / "plan.yaml").unlink()
    await sources.refresh_plans(index)
    assert index.plan_items == {}


async def test_mcp_tools_show_planned_work(kb):
    storage, index, sources = kb
    mcp = create_mcp_server(storage, index, KnowledgeGraph(index), sources)

    async def call(name, **args):
        return str(await mcp.call_tool(name, args))

    backlinks = await call("get_backlinks", article_id="login")
    assert "Plan items that mention it" in backlinks
    assert "src:plan/DP-2" in backlinks
    assert "DP-" not in await call("list_articles")
    assert "src:plan/DP-2 → [[future]]" in await call("kb_health")
    assert "Error" in await call("save_article", article_id="src:plan/DP-1", title="x", article_type="leaf",
                                 tags=[], categories=[], content="x")


async def test_attachments_are_shown_and_served(kb, plan):
    storage, index, sources = kb
    media = plan / "media"
    media.mkdir()
    (media / "sketch 1.svg").write_text("<svg/>", encoding="utf-8")
    (media / "sketch 1.svg.meta").write_text("title: First [draft]\n", encoding="utf-8")
    (media / "notes.txt").write_text("Notes", encoding="utf-8")
    write_item(plan, "DP-1", "See [[file:sketch 1.svg]], [[file:notes.txt|the notes]], [[file:gone.pdf]] and `[[file:notes.txt]]`.",
               kind="feature", title="Login", attachments=["sketch 1.svg"])
    await sources.refresh_plans(index)

    content = (await read_article("src:plan/DP-1", storage, index, sources)).content
    assert (
        "See ![First  draft](/api/sources/plan/assets/sketch%201.svg), [the notes](/api/sources/plan/assets/notes.txt), "
        "gone.pdf (missing file) and `[[file:notes.txt]]`."
    ) in content
    assert "## Attachments\n\n- [First  draft](/api/sources/plan/assets/sketch%201.svg)" in content
    assert not [link for link in sources.plugins["plan"]._links["src:plan/DP-1"] if "file:" in link.target_id]

    app = FastAPI()
    app.include_router(sources_router, prefix="/api")
    app.state.source_manager = sources
    client = TestClient(app)
    svg = client.get("/api/sources/plan/assets/sketch%201.svg")
    assert svg.status_code == 200
    assert svg.headers["content-security-policy"] == "sandbox"  # its scripts must not run
    for name in ("sketch%201.svg.meta", "..%2Fplan.yaml", "../plan.yaml", "gone.pdf", "%2Fetc%2Fpasswd"):
        assert client.get(f"/api/sources/plan/assets/{name}").status_code == 404
