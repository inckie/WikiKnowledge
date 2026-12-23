import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from wikiknowledge.core.locks import KBLockManager, LockError


def test_lock_acquire_and_release_writes_metadata(tmp_path):
    mgr = KBLockManager(tmp_path, client="test-client")

    with mgr.lock_article("my-article") as payload:
        lock_file = tmp_path / ".locks" / "articles" / "my-article.lock"
        assert lock_file.is_file()
        stored = json.loads(lock_file.read_text(encoding="utf-8"))
        assert stored["target"] == "my-article"
        assert stored["pid"] == os.getpid()
        assert stored["client"] == "test-client"
        assert stored["acquired_at"] == payload["acquired_at"]
        assert stored["ttl_seconds"] == 300.0

    assert not lock_file.exists()


def test_lock_conflict_reports_pid_and_client(tmp_path, monkeypatch):
    mgr1 = KBLockManager(tmp_path, client="web-ui")
    mgr2 = KBLockManager(tmp_path, client="antigravity-plugin")

    # Pretend another live PID holds the lock
    fake_pid = os.getpid() + 99999
    lock_file = tmp_path / ".locks" / "articles" / "overview.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text(
        json.dumps(
            {
                "target": "overview",
                "pid": fake_pid,
                "client": "web-ui",
                "acquired_at": datetime.now(timezone.utc).isoformat(),
                "ttl_seconds": 300.0,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("wikiknowledge.core.locks._pid_alive", lambda pid: pid == fake_pid)

    with pytest.raises(LockError) as exc_info:
        with mgr2.lock_article("overview"):
            pass

    err = str(exc_info.value)
    assert "overview" in err
    assert str(fake_pid) in err
    assert "web-ui" in err
    # Original lock file remains untouched
    assert lock_file.exists()


def test_dead_pid_lock_is_swept_and_reacquired(tmp_path, monkeypatch):
    mgr = KBLockManager(tmp_path, client="antigravity-plugin")
    lock_file = tmp_path / ".locks" / "articles" / "stale-art.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text(
        json.dumps(
            {
                "target": "stale-art",
                "pid": 424242,
                "client": "crashed-client",
                "acquired_at": datetime.now(timezone.utc).isoformat(),
                "ttl_seconds": 300.0,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("wikiknowledge.core.locks._pid_alive", lambda pid: False)

    with mgr.lock_article("stale-art") as payload:
        assert payload["pid"] == os.getpid()
        assert payload["client"] == "antigravity-plugin"

    assert not lock_file.exists()


def test_expired_ttl_lock_is_swept_and_reacquired(tmp_path, monkeypatch):
    mgr = KBLockManager(tmp_path, client="antigravity-plugin", ttl_seconds=10.0)
    lock_file = tmp_path / ".locks" / "articles" / "old-art.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    expired = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    lock_file.write_text(
        json.dumps(
            {
                "target": "old-art",
                "pid": 11111,
                "client": "hung-client",
                "acquired_at": expired,
                "ttl_seconds": 10.0,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("wikiknowledge.core.locks._pid_alive", lambda pid: True)

    with mgr.lock_article("old-art") as payload:
        assert payload["pid"] == os.getpid()
        assert payload["client"] == "antigravity-plugin"


def test_kb_lock_blocks_article_lock_from_other_pid(tmp_path, monkeypatch):
    mgr = KBLockManager(tmp_path, client="antigravity-plugin")
    kb_lock = tmp_path / ".locks" / "_kb.lock"
    kb_lock.parent.mkdir(parents=True, exist_ok=True)
    other_pid = 88888
    kb_lock.write_text(
        json.dumps(
            {
                "target": "_kb",
                "pid": other_pid,
                "client": "web-ui",
                "acquired_at": datetime.now(timezone.utc).isoformat(),
                "ttl_seconds": 300.0,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("wikiknowledge.core.locks._pid_alive", lambda pid: pid == other_pid)

    with pytest.raises(LockError) as exc_info:
        with mgr.lock_article("any-article"):
            pass

    assert "_kb" in str(exc_info.value)
    assert "web-ui" in str(exc_info.value)


def test_list_locks_and_revision_marker(tmp_path):
    mgr = KBLockManager(tmp_path, client="test-client")
    assert mgr.read_revision() is None
    assert mgr.list_locks() == []

    rev1 = mgr.bump_revision()
    assert mgr.read_revision() == rev1
    time.sleep(0.002)
    rev2 = mgr.bump_revision()
    assert rev2 != rev1
    assert mgr.read_revision() == rev2

    with mgr.lock_kb():
        with mgr.lock_article("nested/id:1"):
            locks = mgr.list_locks()
            targets = {entry["target"] for entry in locks}
            assert targets == {"_kb", "nested/id:1"}

    assert mgr.list_locks() == []


def test_locks_dir_ignores_itself_in_git(tmp_path):
    gitignore = tmp_path / ".locks" / ".gitignore"

    KBLockManager(tmp_path).bump_revision()
    assert gitignore.read_text(encoding="utf-8") == "*\n"

    # An existing file is left alone
    gitignore.write_text("custom\n", encoding="utf-8")
    with KBLockManager(tmp_path).lock_article("a"):
        pass
    assert gitignore.read_text(encoding="utf-8") == "custom\n"


def test_unwritable_gitignore_does_not_block_locking(tmp_path, monkeypatch):
    real_open = Path.open

    def failing_open(self, *args, **kwargs):
        if self.name == ".gitignore":
            raise PermissionError("denied")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)
    with KBLockManager(tmp_path).lock_article("a"):
        assert (tmp_path / ".locks" / "articles" / "a.lock").is_file()


def test_embeddings_lock_waits_for_another_process(tmp_path):
    locks = KBLockManager(tmp_path, client="one")
    held, released = threading.Event(), []

    def hold():
        with locks.lock_embeddings():
            held.set()
            time.sleep(0.2)
            released.append(True)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait()
    assert [lock["target"] for lock in locks.list_locks()] == ["_embeddings"]
    with pytest.raises(LockError):
        with locks.lock_embeddings(wait_seconds=0):
            pass
    with locks.lock_embeddings():
        assert released
    thread.join()
    assert not locks.embeddings_lock_path.exists()


def test_release_retries_while_another_process_reads_the_lock(tmp_path, monkeypatch):
    """On Windows a file that is open elsewhere cannot be deleted."""
    locks = KBLockManager(tmp_path)
    unlink, failures = Path.unlink, [PermissionError(), PermissionError()]

    def busy(self, missing_ok=False):
        if self == locks.embeddings_lock_path and failures:
            raise failures.pop()
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", busy)
    with locks.lock_embeddings():
        pass
    assert not locks.embeddings_lock_path.exists()
