"""Tests for the SQLite revision store and the git history import."""

import subprocess

import pytest

from wikiknowledge.storage.revision_store import (
    ConflictError,
    IntegrityError,
    RevisionStore,
    apply_delta,
    make_delta,
)
from wikiknowledge.tools.git_import import GitRepo, import_history, verify

PNG = b"\x89PNG\r\n\x1a\n\0\0binary"


@pytest.fixture
def store(tmp_path):
    s = RevisionStore(tmp_path / "kb.sqlite")
    yield s
    s.close()


def _create(store, path, data):
    with store.changeset("alex") as cs:
        return cs.create(path, data)


def _write(store, guid, data, **kwargs):
    with store.changeset("alex") as cs:
        return cs.write(guid, data, **kwargs)


@pytest.mark.parametrize("old, new", [
    ("", "text\n"),
    ("text\n", ""),
    ("a\r\nb\r\n", "a\nb\n"),
    ("Привет 100% + tab\there\n", "Привет, мир 😀 100%\n"),
    ("😀😁\n", "😁😀😀\n"),
])
def test_delta_round_trip(old, new):
    assert apply_delta(new, make_delta(new, old)) == old


@pytest.mark.parametrize("interval", [3, 50])
def test_all_revisions_rebuild(tmp_path, interval):
    store = RevisionStore(tmp_path / "kb.sqlite", snapshot_interval=interval)
    line = "A line of article text that stays the same, number %d.\n"
    base = "".join(line % i for i in range(60))
    versions = [f"{base}Edit {i}\n".encode() for i in range(10)]
    guid = _create(store, "articles/a.md", versions[0])
    for version in versions[1:]:
        _write(store, guid, version)

    assert [store.read(guid, rev) for rev in range(1, 11)] == versions
    assert store.read(guid) == versions[-1]
    assert store.db.execute("SELECT text FROM node").fetchone()[0].encode() == versions[-1]
    full = store.db.execute("SELECT rev FROM revision WHERE encoding = 'full'").fetchall()
    assert [rev for rev, in full] == ([3, 6, 9] if interval == 3 else [])
    store.close()


def test_unchanged_write_adds_no_revision(store):
    guid = _create(store, "articles/a.md", b"one")
    assert _write(store, guid, b"one") == 1


def test_rename_keeps_history_and_old_path_resolves(store):
    guid = _create(store, "articles/old.md", b"one")
    with store.changeset("alex") as cs:
        cs.rename(guid, "articles/new.md")
    _write(store, guid, b"two")

    assert store.resolve("articles/new.md").guid == guid
    assert store.resolve("articles/old.md").guid == guid
    assert [(r.op, r.path) for r in store.history(guid)] == [
        ("create", "articles/old.md"),
        ("rename", "articles/new.md"),
        ("update", "articles/new.md"),
    ]
    assert [store.read(guid, rev) for rev in (1, 2, 3)] == [b"one", b"one", b"two"]

    other = _create(store, "articles/old.md", b"other")
    assert store.resolve("articles/old.md").guid == other


def test_delete_frees_path_and_restore_continues_history(store):
    guid = _create(store, "articles/a.md", b"one")
    with store.changeset("alex") as cs:
        cs.delete(guid)
    with pytest.raises(KeyError):
        store.resolve("articles/a.md")
    with pytest.raises(KeyError):
        _write(store, guid, b"two")
    assert store.tree(1) == {"articles/a.md": (guid, 1)}
    assert store.tree(2) == {}

    replacement = _create(store, "articles/a.md", b"unrelated")
    assert replacement != guid
    with store.changeset("alex") as cs:
        cs.restore(guid, "articles/a-restored.md")
    assert store.read(guid) == b"one"
    assert [n.path for n in store.list_nodes()] == ["articles/a-restored.md", "articles/a.md"]


def test_binary_content(store):
    guid = _create(store, "media/logo.png", PNG)
    copy = _create(store, "media/copy.png", PNG)
    _write(store, guid, PNG + b"2")
    with store.changeset("alex") as cs:
        cs.rename(guid, "media/renamed.png")
    _write(store, guid, b"now text")
    _write(store, guid, PNG)

    assert [store.read(guid, rev) for rev in range(1, 6)] == [
        PNG, PNG + b"2", PNG + b"2", b"now text", PNG,
    ]
    assert store.read(copy) == PNG
    assert store.db.execute("SELECT COUNT(*) FROM blob").fetchone()[0] == 2


def test_binary_deleted_at_head(store):
    guid = _create(store, "media/logo.png", PNG)
    with store.changeset("alex") as cs:
        cs.delete(guid)
    assert store.read(guid, 1) == PNG


def test_conflicting_edit_is_refused_across_connections(tmp_path, store):
    guid = _create(store, "articles/a.md", b"one")
    other = RevisionStore(tmp_path / "kb.sqlite")
    base = other.get_node(guid).rev
    _write(store, guid, b"from the first user", base_rev=base)
    with pytest.raises(ConflictError) as error:
        _write(other, guid, b"from the second user", base_rev=base)
    assert (error.value.base_rev, error.value.head_rev) == (1, 2)
    assert other.read(guid) == b"from the first user"
    other.close()


def test_read_is_not_torn_by_a_parallel_save(tmp_path, store, monkeypatch):
    text = "".join(f"Line {i} of the article\n" for i in range(50))
    guid = _create(store, "articles/a.md", f"{text}one".encode())
    _write(store, guid, f"{text}two".encode())
    reader = RevisionStore(tmp_path / "kb.sqlite")
    rebuild = reader._rebuild

    def save_then_rebuild(*args):
        _write(store, guid, f"new start\n{text}three".encode())
        return rebuild(*args)

    monkeypatch.setattr(reader, "_rebuild", save_then_rebuild)
    assert reader.read(guid, 1) == f"{text}one".encode()
    reader.close()


def test_failed_changeset_leaves_no_trace(store):
    guid = _create(store, "articles/a.md", b"one")
    with pytest.raises(RuntimeError):
        with store.changeset("alex") as cs:
            cs.write(guid, b"two")
            cs.create("articles/b.md", b"new")
            raise RuntimeError
    assert store.read(guid) == b"one"
    assert len(store.list_nodes()) == 1
    assert store.db.execute("SELECT COUNT(*) FROM changeset").fetchone()[0] == 1


def test_damaged_history_is_detected(store):
    guid = _create(store, "articles/a.md", b"one")
    _write(store, guid, b"two")
    store.db.execute("UPDATE node SET text = 'changed behind the back', hash = 'x'")
    store.db.execute("UPDATE revision SET encoding = 'same', data = NULL WHERE rev = 1")
    with pytest.raises(IntegrityError):
        store.read(guid, 1)


def test_git_import(tmp_path, store):
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=Alex", "-c", "user.email=a@example.com",
             "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
            cwd=root, check=True, capture_output=True,
        )

    def commit(message, files=None, remove=()):
        for path in remove:
            (root / path).unlink()
        for path, data in (files or {}).items():
            (root / path).parent.mkdir(exist_ok=True)
            (root / path).write_bytes(data)
        git("add", "-A")
        git("commit", "-m", message)

    body = b"".join(b"Line %d of the article\n" % i for i in range(20))
    git("init", "-b", "main")
    commit("add", {"articles/a.md": body, "articles/topic.md": b"leaf", "media/i.png": PNG})
    commit("rename and edit", {"articles/b.md": body + b"more\n"}, remove=["articles/a.md"])
    commit("make it a category", {"categories/topic.md": b"all new words 123"},
           remove=["articles/topic.md"])
    commit("delete", remove=["articles/b.md"])
    git("checkout", "-b", "side")
    commit("side 1", {"articles/имя.md": b"draft"})
    commit("side 2", {"articles/имя.md": b"final"})
    git("checkout", "main")
    commit("bring back", {"articles/b.md": b"rewritten"})
    git("merge", "--no-ff", "-m", "merge", "side")

    repo = GitRepo(root)
    assert import_history(repo, store) == 6
    compared, differences = verify(repo, store)
    assert (compared, differences) == (3 + 3 + 3 + 2 + 3 + 4, 0)

    b = store.resolve("articles/b.md")
    assert [r.op for r in store.history(b.guid)] == [
        "create", "rename", "delete", "restore", "update",
    ]
    assert store.resolve("articles/a.md").guid == b.guid
    assert [r.op for r in store.history(store.resolve("categories/topic.md").guid)] == [
        "create", "rename",
    ]
    # Verification has to notice a wrong database.
    store.db.execute("UPDATE node SET text = 'wrong' WHERE path = 'categories/topic.md'")
    assert verify(repo, store)[1] > 0
