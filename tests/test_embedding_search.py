"""The embedding index follows article edits."""

import asyncio
import json

import numpy as np
import pytest

from wikiknowledge.core import embedding_search
from wikiknowledge.core.embedding_search import EmbeddingSearchService
from wikiknowledge.core.graph import KnowledgeGraph
from wikiknowledge.core.index import KnowledgeIndex, rebuild_full_index
from wikiknowledge.core.plugins.manager import SourceManager
from wikiknowledge.core.refactor import rename_article
from wikiknowledge.core.search_log import top_misses
from wikiknowledge.mcp_server import create_mcp_server
from wikiknowledge.storage.factory import create_kb, open_storage
from wikiknowledge.storage.models import Article, ArticleMeta, ArticleType
from wikiknowledge.tools.mcp_stdio import create_stdio_mcp_server

WORDS = ["gravity", "kitchen", "music"]


class FakeModel:
    """One dimension per known word, plus one that is always set a little."""

    def __init__(self):
        self.encoded = []

    def encode(self, texts):
        self.encoded.extend(texts)
        return np.array([[text.lower().count(w) for w in WORDS] + [0.01] for text in texts])


class Wiki:
    def __init__(self, path, storage, index, sources):
        self.path, self.storage, self.index, self.sources = path, storage, index, sources

    async def service(self, enabled=True):
        service = EmbeddingSearchService(self.path)
        service._model = FakeModel()
        service.save_settings(enabled)
        await service.initialize(self.storage, self.index, self.sources)
        return service

    async def save(self, article_id, content, title="Note"):
        meta = ArticleMeta(id=article_id, title=title, type=ArticleType.LEAF)
        meta = await self.storage.save_article(Article(meta=meta, content=content))
        self.index.rebuild_article(article_id, meta, content)


@pytest.fixture(params=["markdown", "sqlite"])
async def wiki(request, tmp_path, monkeypatch):
    monkeypatch.setattr(embedding_search, "UPDATE_DELAY", 0.01)
    await create_kb(tmp_path, "Test", request.param)
    storage = open_storage(tmp_path)
    await storage.initialize()
    index, sources = KnowledgeIndex(), SourceManager(tmp_path)
    await rebuild_full_index(index, storage, sources)
    wiki = Wiki(tmp_path, storage, index, sources)
    await wiki.save("one", "About the kitchen")
    await wiki.save("two", "About music")
    yield wiki
    if hasattr(storage, "close"):
        storage.close()


async def settled(service):
    """Wait for the first build and for the updates that were asked for."""
    for _ in range(500):
        await asyncio.sleep(0.01)
        task = service._update_task
        if service.status in ("ready", "error") and (task is None or task.done()):
            return
    raise AssertionError("indexing did not finish")


def found(service, query):
    return {hit["id"] for hit in service.search(query)}


async def test_index_follows_save_rename_and_delete(wiki):
    service = await wiki.service()
    await settled(service)
    assert found(service, "kitchen") == {"one"}

    service._model.encoded.clear()
    await wiki.save("one", "About gravity")
    await settled(service)
    assert found(service, "gravity") == {"one"}
    assert found(service, "kitchen") == set()

    await rename_article(wiki.storage, wiki.index, "one", "physics")
    await settled(service)
    assert found(service, "gravity") == {"physics"}

    await wiki.storage.delete_article("physics")
    wiki.index.remove_article("physics")
    await settled(service)
    assert found(service, "gravity") == set()
    assert found(service, "music") == {"two"}


async def test_only_new_text_is_embedded(wiki):
    service = await wiki.service()
    await settled(service)
    service._model.encoded.clear()
    await wiki.save("one", "About gravity")
    await settled(service)
    assert service._model.encoded == ["Note: About gravity"]


async def test_edits_made_close_together_share_an_update(wiki, monkeypatch):
    service = await wiki.service()
    await settled(service)
    builds = []
    build = service._build_index

    async def counted(*args, **kwargs):
        builds.append(1)
        await build(*args, **kwargs)

    monkeypatch.setattr(service, "_build_index", counted)
    monkeypatch.setattr(embedding_search, "UPDATE_DELAY", 0.3)
    for n in range(10):
        await wiki.save(f"song-{n}", "music")
    await settled(service)
    assert len(builds) == 1
    assert len(found(service, "music")) == 11


async def test_edit_during_an_update_is_not_lost(wiki, monkeypatch):
    service = await wiki.service()
    await settled(service)
    collect = service._collect_articles
    edited = []

    async def edit_after_reading(*args):
        articles = await collect(*args)
        if not edited:
            edited.append(1)
            await wiki.save("two", "About gravity")
        return articles

    monkeypatch.setattr(service, "_collect_articles", edit_after_reading)
    await wiki.save("one", "About gravity")
    await settled(service)
    assert found(service, "gravity") == {"one", "two"}


async def test_rebuild_during_an_update_is_not_skipped(wiki):
    service = await wiki.service()
    await settled(service)
    service._model.encoded.clear()
    async with service._indexing_lock:
        rebuild = asyncio.create_task(service.start_background_indexing(*service._sources))
        await asyncio.sleep(0)
        assert service.status == "indexing"
    await rebuild
    assert service.status == "ready"
    assert "Note: About music" in service._model.encoded


async def test_changes_made_while_off_are_picked_up_from_the_cache(wiki):
    first = await wiki.service()
    await settled(first)
    wiki.index.change_listeners.clear()
    await wiki.save("one", "About gravity")

    second = await wiki.service()
    assert second.status == "ready"
    await settled(second)
    assert found(second, "gravity") == {"one"}
    second._model.encoded.clear()

    third = await wiki.service()
    await settled(third)
    assert third._model.encoded == []


@pytest.mark.parametrize("damage", ["interrupted", "other model", "mismatch"])
async def test_unusable_cache_is_built_again(wiki, damage):
    service = await wiki.service()
    await settled(service)
    meta = service.cache_dir / "meta.json"
    if damage == "interrupted":
        meta.unlink()
    elif damage == "other model":
        meta.write_text(json.dumps({"model_name": "other"}))
    else:
        (service.cache_dir / "chunks.json").write_text("[]")

    again = await wiki.service()
    assert again.status != "ready"
    await settled(again)
    assert found(again, "kitchen") == {"one"}


async def test_failed_update_keeps_the_index_and_is_tried_again(wiki, monkeypatch):
    service = await wiki.service()
    await settled(service)
    encode = service._model.encode

    def fail(texts):
        raise RuntimeError("no model")

    service._model.encode = fail
    await wiki.save("one", "About gravity")
    await settled(service)
    assert (service.status, service.last_error) == ("ready", "no model")

    service._model.encode = encode
    assert found(service, "music") == {"two"}
    await wiki.save("two", "About music and gravity")
    await settled(service)
    assert service.last_error is None
    assert found(service, "gravity") == {"one", "two"}


async def test_nothing_runs_while_disabled(wiki):
    service = await wiki.service(enabled=False)
    await wiki.save("one", "About gravity")
    assert service._update_task is None
    assert not service.cache_dir.exists()


async def mcp_search(wiki, service, query):
    mcp = create_mcp_server(
        wiki.storage, wiki.index, KnowledgeGraph(wiki.index), wiki.sources, embedding_service=service
    )
    return (await mcp.call_tool("search", {"query": query}))[0][0].text


async def test_mcp_search_adds_articles_with_a_similar_meaning(wiki):
    service = await wiki.service()
    await settled(service)
    encode = service._model.encode
    service._model.encode = lambda texts: encode([t.replace("song", "music") for t in texts])

    text = await mcp_search(wiki, service, "song")
    assert text.startswith("No article contains the words of 'song'.")
    assert "Similar in meaning" in text and "two:" in text and "one:" not in text
    assert top_misses(wiki.path) == [("song", 1, 1)]

    await wiki.save("three", "A song")
    text = await mcp_search(wiki, service, "song")
    words, meaning = text.split("Similar in meaning")
    assert "three:" in words and "two:" in meaning


async def test_mcp_search_is_by_keyword_when_disabled(wiki):
    service = await wiki.service(enabled=False)
    assert await mcp_search(wiki, service, "song") == "No results for 'song'."
    assert "two:" in await mcp_search(wiki, service, "music")


async def test_cache_is_not_saved_while_another_process_holds_the_lock(wiki, monkeypatch):
    service = await wiki.service()
    await settled(service)
    saved = (service.cache_dir / "chunks.json").read_bytes()
    lock = service._locks.lock_embeddings
    monkeypatch.setattr(service._locks, "lock_embeddings", lambda: lock(wait_seconds=0))

    with lock():
        await wiki.save("one", "About gravity")
        await settled(service)
        assert found(service, "gravity") == {"one"}
        assert (service.cache_dir / "chunks.json").read_bytes() == saved

    await wiki.save("two", "About gravity")
    await settled(service)
    assert b"About gravity" in (service.cache_dir / "chunks.json").read_bytes()


async def test_stdio_server_shares_settings_and_cache(wiki, monkeypatch):
    monkeypatch.setattr(EmbeddingSearchService, "_get_model", lambda self: FakeModel())
    mcp, manager = create_stdio_mcp_server(config_path=wiki.path / "none.json", client_name="plugin")

    async def call(tool, **arguments):
        return (await mcp.call_tool(tool, arguments))[0][0].text

    async def search():
        # Similar to the article about music, without its words
        return await call("search", query="musical")

    await call("use_kb", kb=str(wiki.path))
    assert await search() == "No results for 'musical'."

    # The web UI turns it on and builds the cache.
    web = await wiki.service()
    await settled(web)
    await call("use_kb", kb=str(wiki.path))
    plugin = manager.active.embedding_service
    await settled(plugin)
    text = await search()
    assert "Similar in meaning" in text and "two:" in text

    # What the plugin saves is in the cache for the next process.
    await call("update_article", article_id="one", content="About gravity")
    await settled(plugin)
    chunks = json.loads((plugin.cache_dir / "chunks.json").read_text(encoding="utf-8"))
    assert "Note: About gravity" in [c["text"] for c in chunks]
