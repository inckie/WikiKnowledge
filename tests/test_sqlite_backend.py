"""Tests for the SQLite storage backend and for creating SQLite knowledge bases."""

import json
import subprocess

import pytest

from wikiknowledge.core.index import KnowledgeIndex, rebuild_full_index
from wikiknowledge.core.plugins.manager import SourceManager
from wikiknowledge.core.refactor import rename_article
from wikiknowledge.storage.base import EditConflictError, edit_author
from wikiknowledge.storage.factory import create_kb, open_storage
from wikiknowledge.storage.markdown_backend import MarkdownStorageBackend
from wikiknowledge.storage.models import Article, ArticleMeta, ArticleType, ResourceMeta
from wikiknowledge.storage.revision_store import RevisionStore
from wikiknowledge.storage.sqlite_backend import SqliteStorageBackend
from wikiknowledge.tools import kbctl
from wikiknowledge.tools.git_import import GitRepo, import_history


@pytest.fixture
async def storage(tmp_path):
    s = SqliteStorageBackend(tmp_path)
    await s.initialize()
    yield s
    s.close()


def _article(article_id, content="", **meta):
    return Article(meta=ArticleMeta(id=article_id, title=article_id.title(), **meta), content=content)


def _ops(storage, article_id):
    node = storage._article_node(article_id)
    return [(r.op, r.path, r.author) for r in storage.store.history(node.guid)]


async def test_metadata_tables_follow_the_articles(storage):
    await storage.save_article(_article("b", tags=["z", "a"], categories=["top"]))
    await storage.save_article(_article("a", tags=["a"]))
    await storage.save_article(_article("top", type=ArticleType.CATEGORY))

    [meta] = await storage.get_by_category("top")
    assert (meta.id, meta.tags) == ("b", ["z", "a"])
    assert meta == (await storage.get_article("b")).meta
    assert [m.id for m in await storage.get_by_tag("a")] == ["a", "b"]
    assert await storage.get_all_tags() == {"a": 2, "z": 1}
    assert [m.id for m in await storage.get_all_categories()] == ["top"]

    await storage.delete_article("b")
    assert await storage.get_all_tags() == {"a": 1}
    assert await storage.get_by_category("top") == []


async def test_reopened_kb_has_everything(tmp_path, storage):
    await storage.save_article(_article("a", "See [[b]]\n\nПривет", tags=["t"]))
    await storage.save_resource("i.png", b"\0", ResourceMeta(id="i.png", title="I", filename="i.png", related=["a"]))
    other = open_storage(tmp_path)
    await other.initialize()
    assert isinstance(other, SqliteStorageBackend) and other.load_errors == {}
    snapshot = await other.index_snapshot()
    assert snapshot.links["a"][0].target_id == "b"
    assert snapshot.resource_links["i.png"][0].target_id == "a"
    assert (await other.get_article("a")).content == "See [[b]]\n\nПривет"
    assert (await other.get_resource("i.png")).data == b"\0"
    assert [m.id for m in await other.search("ПРИВЕТ")] == ["a"]
    assert [link.source_id for link in await other.get_backlinks("b")] == ["a"]
    other.close()


async def test_rename_and_type_change_keep_history(storage):
    await storage.save_article(_article("old", "one"))
    article = await storage.get_article("old")
    article.meta.type = ArticleType.CATEGORY
    token = edit_author.set("claude-code")
    await storage.save_article(article)
    edit_author.reset(token)
    article = await storage.get_article("old")
    article.meta.id = "new"
    await storage.rename_article("old", article)
    assert _ops(storage, "new") == [
        ("create", "articles/old.md", "web"),
        ("rename", "categories/old.md", "claude-code"),
        ("rename", "categories/new.md", "web"),
    ]


async def test_failed_rename_changes_nothing(tmp_path, storage, monkeypatch):
    await storage.save_article(_article("old"))
    await storage.save_article(_article("one", "[[old]]"))
    await storage.save_article(_article("two", "[[old]]"))
    index = KnowledgeIndex()
    await rebuild_full_index(index, storage, SourceManager(tmp_path))

    save, saved = storage._index_article, []

    def fail_on_the_last(node_id, meta):
        saved.append(meta.id)
        if len(saved) == 3:
            raise OSError("disk full")
        save(node_id, meta)

    monkeypatch.setattr(storage, "_index_article", fail_on_the_last)
    with pytest.raises(OSError):
        await rename_article(storage, index, "old", "new")
    monkeypatch.undo()

    assert await storage.article_exists("old") and not await storage.article_exists("new")
    assert [(await storage.get_article(i)).content for i in ("one", "two")] == ["[[old]]"] * 2
    assert index.get_meta("old") and len(index.what_links_here("old")) == 2

    await rename_article(storage, index, "old", "new")
    changesets = storage.db.execute("SELECT message FROM changeset ORDER BY id").fetchall()
    assert [m for m, in changesets][3:] == ["Rename old to new"]
    assert len(index.what_links_here("new")) == 2


async def test_edit_from_another_process_is_refused(tmp_path, storage):
    await storage.save_article(_article("a", "one"))
    other = SqliteStorageBackend(tmp_path)
    await other.initialize()
    stale = await other.get_article("a")
    await storage.save_article(_article("a", "two"))
    stale.content = "lost"
    with pytest.raises(EditConflictError):
        await other.save_article(stale)
    assert (await other.get_article("a")).content == "two"

    stale = await other.get_article("a")
    await storage.delete_article("a")
    with pytest.raises(EditConflictError):
        await other.save_article(stale)
    other.close()


async def test_resource_file_names(storage):
    def meta(resource_id, filename):
        return ResourceMeta(id=resource_id, title=resource_id, filename=filename)

    await storage.save_resource("logo", b"\0one", meta("logo", "logo.png"))
    await storage.save_resource("logo", b"\0two", meta("logo", "new-logo.png"))
    with pytest.raises(ValueError, match="used by resource 'logo'"):
        await storage.save_resource("other", b"\0", meta("other", "new-logo.png"))
    await storage.save_resource("other", b"\0", meta("other", "other.png"))
    with pytest.raises(FileExistsError):
        await storage.rename_resource("other", "new-logo")

    renamed = await storage.rename_resource("logo", "brand")
    assert renamed.filename == "brand.png"
    assert (await storage.get_resource("brand")).data == b"\0two"
    node = storage.store.find("media/brand.png")
    assert [storage.store.read(node.guid, r.rev) for r in storage.store.history(node.guid)] == [
        b"\0one", b"\0two", b"\0two",
    ]
    await storage.delete_resource("brand")
    assert [m.id for m in await storage.list_resources()] == ["other"]


async def test_opening_imported_history(tmp_path):
    repo = tmp_path / "repo"
    (repo / "articles").mkdir(parents=True)
    (repo / "articles" / "good.md").write_text("---\ntitle: Good\ntags: [t]\n---\nText")
    (repo / "articles" / "bad.md").write_text("---\ntitle: a: b\n---\nText")
    (repo / "articles" / "twin.md").write_text("---\nid: good\n---\nText")
    for args in (["init"], ["add", "-A"], ["-c", "user.name=a", "-c", "user.email=a@example.com",
                                           "-c", "commit.gpgsign=false", "commit", "-m", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    kb = tmp_path / "kb"
    kb.mkdir()
    store = RevisionStore(kb / "kb.sqlite")
    import_history(GitRepo(repo), store)
    store.close()

    storage = open_storage(kb)
    for _ in range(2):  # errors are reported on every start
        await storage.initialize()
        assert set(storage.load_errors) == {"articles/bad.md", "articles/twin.md"}
    good = await storage.get_article("good")
    # No `modified` in the file: the time must not differ between two reads.
    assert good.meta.modified == (await storage.get_article("good")).meta.modified

    await storage.save_article(_article("bad", "fixed"))
    assert (await storage.get_article("bad")).content == "fixed"
    assert set(storage.load_errors) == {"articles/twin.md"}
    storage.close()


async def test_markdown_article_without_modified_time_can_be_edited(tmp_path):
    storage = MarkdownStorageBackend(tmp_path)
    (tmp_path / "articles" / "a.md").write_text("Just text")
    first, second = [(await storage.get_article("a")).meta.modified for _ in range(2)]
    assert first == second


async def test_create_kb_does_not_mix_kinds(tmp_path):
    assert await create_kb(tmp_path / "db", "My KB", "sqlite")
    assert [p.name for p in (tmp_path / "db").iterdir()] == ["kb.sqlite"]
    assert not await create_kb(tmp_path / "db", "Other")
    with pytest.raises(ValueError, match="already holds a SQLite"):
        await create_kb(tmp_path / "db", "Other", "markdown")

    assert await create_kb(tmp_path / "files", "My KB")
    assert isinstance(open_storage(tmp_path / "files"), MarkdownStorageBackend)
    with pytest.raises(ValueError, match="already holds a markdown"):
        await create_kb(tmp_path / "files", "Other", "sqlite")
    assert not (tmp_path / "files" / "kb.sqlite").exists()
    with pytest.raises(ValueError, match="Unknown backend"):
        await create_kb(tmp_path / "x", "Other", "mongo")

    storage = open_storage(tmp_path / "db")
    await storage.initialize()
    assert (await storage.get_article("overview")).title == "My KB"
    storage.close()


def test_kbctl_init(tmp_path, capsys):
    config = tmp_path / "config.json"

    def init(name, folder, *args):
        return kbctl.main(["--config", str(config), "init", name, str(tmp_path / folder), *args])

    assert init("Pure", "pure", "--sqlite") == 0
    assert init("Files", "files") == 0
    assert "kbctl up Files" in capsys.readouterr().out
    assert (tmp_path / "pure" / "kb.sqlite").is_file()
    assert (tmp_path / "files" / "categories" / "overview.md").is_file()

    entries = json.loads(config.read_text())["knowledge_bases"]
    assert {name: entry["port"] for name, entry in entries.items()} == {"Pure": 8001, "Files": 8002}

    assert init("Pure", "elsewhere", "--sqlite") == 1
    assert init("Mixed", "files", "--sqlite") == 1
    assert "already holds a markdown" in capsys.readouterr().err
    assert json.loads(config.read_text())["knowledge_bases"] == entries
    assert init("Pure", "pure", "--sqlite") == 0
    assert "kept existing" in capsys.readouterr().out
