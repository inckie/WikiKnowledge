"""The API and MCP tools must work on any backend, using only its interface.

Each test runs on the real backends and on a minimal in-memory one that has
nothing beyond `StorageBackend`, so code that reaches into a backend fails here.
"""

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import wikiknowledge
from wikiknowledge.api.articles import router as articles_router
from wikiknowledge.api.resources import router as resources_router
from wikiknowledge.core.graph import KnowledgeGraph
from wikiknowledge.core.index import KnowledgeIndex, rebuild_full_index
from wikiknowledge.core.parser import extract_wiki_links
from wikiknowledge.core.plugins.manager import SourceManager
from wikiknowledge.mcp_server import create_mcp_server
from wikiknowledge.storage.base import IndexSnapshot, StorageBackend
from wikiknowledge.storage.markdown_backend import MarkdownStorageBackend
from wikiknowledge.storage.models import ArticleType, Resource
from wikiknowledge.storage.sqlite_backend import SqliteStorageBackend


class InMemoryStorage(StorageBackend):
    def __init__(self, knowledge_dir):
        super().__init__(knowledge_dir)
        self.articles = {}
        self.resources = {}

    async def initialize(self):
        pass

    async def index_snapshot(self):
        return IndexSnapshot(
            articles={i: a.meta for i, a in self.articles.items()},
            links={i: extract_wiki_links(i, a.content) for i, a in self.articles.items()},
            resources={i: r.meta for i, r in self.resources.items()},
            resource_links={},
        )

    async def get_article(self, article_id):
        return self.articles[article_id].model_copy(deep=True)

    async def article_exists(self, article_id):
        return article_id in self.articles

    async def list_articles(self, article_type=None):
        metas = [a.meta for a in self.articles.values()]
        return [m for m in metas if article_type in (None, m.type)]

    async def save_article(self, article):
        article.meta.modified = datetime.now(timezone.utc)
        self.articles[article.id] = article.model_copy(deep=True)
        return article.meta

    async def rename_article(self, old_id, article):
        del self.articles[old_id]
        return await self.save_article(article)

    async def delete_article(self, article_id):
        del self.articles[article_id]

    async def get_by_tag(self, tag):
        return [m for m in await self.list_articles() if tag in m.tags]

    async def get_by_category(self, category_id):
        return [m for m in await self.list_articles() if category_id in m.categories]

    async def get_all_tags(self):
        tags = [t for m in await self.list_articles() for t in m.tags]
        return {t: tags.count(t) for t in tags}

    async def get_all_categories(self):
        return await self.list_articles(ArticleType.CATEGORY)

    async def get_leaf_sizes(self):
        return {i: len(a.content.encode()) for i, a in self.articles.items()
                if a.meta.type == ArticleType.LEAF}

    async def get_backlinks(self, article_id):
        links = (await self.index_snapshot()).links.values()
        return [link for group in links for link in group if link.target_id == article_id]

    async def search(self, query):
        return [a.meta for a in self.articles.values() if query in a.content]

    async def get_resource(self, resource_id):
        return self.resources[resource_id].model_copy(deep=True)

    async def get_resource_meta(self, resource_id):
        return self.resources[resource_id].meta

    async def list_resources(self):
        return [r.meta for r in self.resources.values()]

    async def save_resource(self, resource_id, data, meta):
        self.resources[resource_id] = Resource(meta=meta, data=data)
        return meta

    async def save_resource_meta(self, meta):
        self.resources[meta.id].meta = meta
        return meta

    async def rename_resource(self, old_id, new_id):
        resource = self.resources.pop(old_id)
        resource.meta.id = resource.meta.filename = new_id
        self.resources[new_id] = resource
        return resource.meta

    async def delete_resource(self, resource_id):
        del self.resources[resource_id]


@pytest.fixture(
    params=[MarkdownStorageBackend, SqliteStorageBackend, InMemoryStorage],
    ids=["markdown", "sqlite", "in-memory"],
)
async def kb(request, tmp_path):
    storage = request.param(tmp_path)
    await storage.initialize()
    index = KnowledgeIndex()
    sources = SourceManager(tmp_path)
    await rebuild_full_index(index, storage, sources)
    return storage, index, sources


@pytest.fixture
def call(kb):
    storage, index, sources = kb
    mcp = create_mcp_server(storage, index, KnowledgeGraph(index), sources)

    async def call_tool(name, **args):
        result = await mcp.call_tool(name, args)
        content = result[0] if isinstance(result, tuple) else result
        return content[0].text

    return call_tool


@pytest.fixture
def client(kb):
    app = FastAPI()
    app.include_router(articles_router, prefix="/api")
    app.include_router(resources_router, prefix="/api")
    app.state.storage, app.state.index, app.state.source_manager = kb
    return TestClient(app)


async def test_mcp_article_tools(kb, call):
    storage, index, _ = kb
    article = dict(title="Physics", article_type="category", tags=["sim"], categories=[], content="Top")
    assert "Created" in await call("save_article", article_id="physics", **article)
    assert "Updated" in await call("save_article", article_id="physics", **article)
    await call("save_article", article_id="gravity", title="Gravity", article_type="leaf",
               tags=[], categories=["physics"], content="Falls. " * 400 + "See [[physics]]")
    assert "Updated" in await call("update_article", article_id="gravity", tags=["sim"])
    assert "sim: 2 article(s)" in await call("get_all_tags")

    assert "Moved" in await call("move_article", article_id="physics", new_id="mechanics")
    assert not await storage.article_exists("physics")
    gravity = await storage.get_article("gravity")
    assert gravity.meta.categories == ["mechanics"] and "[[mechanics]]" in gravity.content

    assert "- gravity: 2." in await call("kb_health", max_kb=1)

    index.build(all_meta={}, all_links={}, all_resource_meta={}, all_resource_links={})
    assert "Successfully rebuilt index" in await call("rescan_sources")
    assert "gravity" in await call("get_backlinks", article_id="mechanics")

    assert "Deleted" in await call("delete_article", article_id="gravity")
    assert "not found" in await call("get_article", article_id="gravity")


async def test_outdated_edits_are_refused(kb, call, client):
    article = dict(article_id="a", title="A", article_type="leaf", tags=[], categories=[])
    await call("save_article", **article, content="one")

    def modified(text):
        return re.search(r"^modified: (.+)$", text, re.M).group(1)

    base = modified(await call("get_article", article_id="a"))
    assert "Updated" in await call("update_article", article_id="a", content="two", base_modified=base)
    for tool, args in [
        ("update_article", {"article_id": "a", "content": "lost"}),
        ("save_article", {**article, "content": "lost"}),
        ("move_article", {"article_id": "a", "new_id": "b", "content": "lost"}),
    ]:
        assert "changed by someone else" in await call(tool, **args, base_modified=base)
    body = {"content": "lost", "base_modified": base}
    assert client.put("/api/articles/a", json=body).status_code == 409
    assert client.post("/api/articles/a/move", json={**body, "new_id": "b"}).status_code == 409

    current = client.get("/api/articles/a").json()
    assert current["content"] == "two"
    body = {"content": "three", "base_modified": current["modified"]}
    saved = client.put("/api/articles/a", json=body).json()
    body = {"content": "four", "base_modified": saved["modified"]}
    assert client.put("/api/articles/a", json=body).status_code == 200


async def test_mcp_resource_tools(kb, call):
    storage, index, _ = kb
    await call("upload_resource", resource_id="logo", title="Logo", data="<svg/>")
    await call("upload_resource", resource_id="photo", title="Photo", data="x", related=["logo-page"])
    await call("save_article", article_id="logo-page", title="Logo page", article_type="leaf",
               tags=[], categories=[], content="[[file:logo]]")

    assert "Moved" in await call("move_resource", resource_id="logo", new_id="brand")
    assert (await storage.get_resource("brand")).data == b"<svg/>"
    assert "[[file:brand]]" in (await storage.get_article("logo-page")).content
    assert "deleted" in await call("delete_resource", resource_id="brand")
    with pytest.raises(KeyError):
        await storage.get_resource_meta("brand")


def test_rest_articles(client):
    body = {"id": "gravity", "title": "Gravity", "content": "Falls"}
    assert client.post("/api/articles", json=body).status_code == 201
    assert client.post("/api/articles", json=body).status_code == 409
    assert client.put("/api/articles/gravity", json={"content": "Pulls"}).status_code == 200
    assert client.post("/api/articles/gravity/move", json={"new_id": "g"}).status_code == 200
    assert client.get("/api/articles/g").json()["content"] == "Pulls"
    assert client.get("/api/articles/gravity").status_code == 404
    assert client.delete("/api/articles/g").status_code == 204


def test_rest_resource_upload_keeps_created_time_when_replacing(client):
    def upload(data, replace):
        return client.post(
            "/api/resources",
            files={"file": ("a.bin", data)},
            data={"resource_id": "a.bin", "title": "A", "replace": replace},
        )

    first = upload(b"\0one", False)
    assert first.status_code == 201
    assert upload(b"\0two", False).status_code == 409
    second = upload(b"\0two", True)
    assert second.json()["created"] == first.json()["created"]
    assert client.get("/api/resources/a.bin/file").content == b"\0two"


def test_only_the_storage_package_knows_the_backends():
    root = Path(wikiknowledge.__file__).parent
    leaks = [
        f"{path.relative_to(root)}: {match}"
        for path in root.rglob("*.py")
        if path.parent.name != "storage"
        for match in re.findall(r"storage\._\w+|\w+_backend\b|MarkdownStorage\w*", path.read_text("utf-8"))
    ]
    assert leaks == []
