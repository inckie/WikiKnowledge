"""Atomic lock-file coordination for parallel WikiKnowledge access.

Provides filesystem-backed locks under ``<kb_dir>/.locks/`` so multiple
processes (for example, the Antigravity direct-disk stdio MCP plugin and the
FastAPI web server) can safely coordinate writes to the same knowledge base
without running a central coordinator daemon.

Lock layout:
    <kb_dir>/.locks/
    ├── _kb.lock                  # KB-wide lock (moves/renames/global refactors)
    ├── _embeddings.lock          # Held while the shared embedding cache is read or written
    ├── kb.rev                    # Revision token bumped on every mutation
    └── articles/
        └── <safe_id>.lock        # Per-article lock

Each lock file is created atomically via ``os.O_CREAT | os.O_EXCL`` and stores
readable JSON with the owning PID, client name, target, acquisition timestamp,
and TTL. Stale locks (dead PID or expired TTL) are swept automatically.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from wikiknowledge.tools.kbctl import _pid_alive

logger = logging.getLogger(__name__)

_UNSAFE_LOCK_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_ACQUIRE_ATTEMPTS = 3
_CORRUPT_LOCK_GRACE_SECONDS = 2.0
_WAIT_INTERVAL_SECONDS = 0.05


class LockError(Exception):
    """Raised when a target is already locked by another active process."""

    def __init__(
        self,
        target: str,
        pid: int | None,
        client: str,
        acquired_at: str,
    ) -> None:
        self.target = target
        self.pid = pid
        self.client = client
        self.acquired_at = acquired_at
        pid_part = f"pid {pid}" if pid is not None else "unknown pid"
        super().__init__(
            f"'{target}' is locked by {client} ({pid_part}) since {acquired_at}"
        )


def _safe_lock_name(target: str) -> str:
    """Turn an article/target ID into a safe single-segment filename."""
    cleaned = _UNSAFE_LOCK_CHARS.sub("_", target).strip("._")
    if not cleaned:
        cleaned = "item"
    return cleaned


def _parse_iso_timestamp(value: str | None) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError):
        return None


def _read_lock_payload(path: Path) -> dict | None:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None


class KBLockManager:
    """Filesystem lock and revision manager scoped to one knowledge base."""

    def __init__(
        self,
        kb_dir: Path | str,
        client: str = "wikiknowledge",
        ttl_seconds: float = 300.0,
    ) -> None:
        self.kb_dir = Path(kb_dir)
        self.client = client
        self.ttl_seconds = float(ttl_seconds)
        self.locks_dir = self.kb_dir / ".locks"
        self.articles_dir = self.locks_dir / "articles"
        self.kb_lock_path = self.locks_dir / "_kb.lock"
        self.embeddings_lock_path = self.locks_dir / "_embeddings.lock"
        self.revision_path = self.locks_dir / "kb.rev"

    def ensure_locks_dir(self) -> None:
        """Create ``.locks/`` with a ``.gitignore`` that hides it from git.

        KBs live in many repositories, so the folder ignores itself instead of
        relying on each repository's own ``.gitignore``.
        """
        self.locks_dir.mkdir(parents=True, exist_ok=True)
        try:
            with (self.locks_dir / ".gitignore").open("x", encoding="utf-8") as f:
                f.write("*\n")
        except FileExistsError:
            pass
        except OSError as e:
            logger.warning("Could not write %s/.gitignore: %s", self.locks_dir, e)

    def _article_lock_path(self, article_id: str) -> Path:
        return self.articles_dir / f"{_safe_lock_name(article_id)}.lock"

    def _is_stale(self, path: Path, payload: dict | None) -> bool:
        now = time.time()
        if payload is None:
            try:
                age = now - path.stat().st_mtime
                return age > _CORRUPT_LOCK_GRACE_SECONDS
            except FileNotFoundError:
                return True

        pid = payload.get("pid")
        if isinstance(pid, int):
            if not _pid_alive(pid):
                return True
        else:
            # Missing/invalid PID: fall back to age check below.
            pass

        ttl = payload.get("ttl_seconds", self.ttl_seconds)
        try:
            ttl_val = float(ttl)
        except (TypeError, ValueError):
            ttl_val = self.ttl_seconds

        acquired_ts = _parse_iso_timestamp(payload.get("acquired_at"))
        if acquired_ts is not None:
            return (now - acquired_ts) > ttl_val

        try:
            return (now - path.stat().st_mtime) > ttl_val
        except FileNotFoundError:
            return True

    def _acquire_file(self, path: Path, target: str) -> dict:
        self.ensure_locks_dir()
        path.parent.mkdir(parents=True, exist_ok=True)
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "target": target,
            "pid": os.getpid(),
            "client": self.client,
            "acquired_at": now_iso,
            "ttl_seconds": self.ttl_seconds,
        }
        encoded = json.dumps(payload, indent=2).encode("utf-8")

        for _ in range(_MAX_ACQUIRE_ATTEMPTS):
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                existing = _read_lock_payload(path)
                if self._is_stale(path, existing):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue
                if existing is None:
                    raise LockError(target, None, "unknown", "just now")
                raise LockError(
                    target=existing.get("target", target),
                    pid=existing.get("pid") if isinstance(existing.get("pid"), int) else None,
                    client=str(existing.get("client", "unknown")),
                    acquired_at=str(existing.get("acquired_at", "unknown")),
                )

            try:
                os.write(fd, encoded)
            finally:
                os.close(fd)
            return payload

        # Final lookup if retries exhausted due to contention
        existing = _read_lock_payload(path) or {}
        raise LockError(
            target=existing.get("target", target),
            pid=existing.get("pid") if isinstance(existing.get("pid"), int) else None,
            client=str(existing.get("client", "unknown")),
            acquired_at=str(existing.get("acquired_at", "unknown")),
        )

    def _release_file(self, path: Path) -> None:
        existing = _read_lock_payload(path)
        # Only unlink if we still own it (or if it's already unreadable/gone)
        if existing is None or existing.get("pid") == os.getpid():
            # Windows refuses to delete a file while another process reads it.
            for _ in range(20):
                try:
                    path.unlink(missing_ok=True)
                    return
                except OSError:
                    time.sleep(0.01)
            logger.warning("Could not remove lock file %s", path)

    def _check_kb_unlocked_for_others(self) -> None:
        if not self.kb_lock_path.exists():
            return
        existing = _read_lock_payload(self.kb_lock_path)
        if self._is_stale(self.kb_lock_path, existing):
            try:
                self.kb_lock_path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        if existing is None:
            raise LockError("_kb", None, "unknown", "just now")
        holder_pid = existing.get("pid")
        if holder_pid != os.getpid():
            raise LockError(
                target=existing.get("target", "_kb"),
                pid=holder_pid if isinstance(holder_pid, int) else None,
                client=str(existing.get("client", "unknown")),
                acquired_at=str(existing.get("acquired_at", "unknown")),
            )

    @contextmanager
    def lock_article(self, article_id: str) -> Iterator[dict]:
        """Acquire an exclusive lock for a single article."""
        self._check_kb_unlocked_for_others()
        path = self._article_lock_path(article_id)
        payload = self._acquire_file(path, article_id)
        try:
            yield payload
        finally:
            self._release_file(path)

    @contextmanager
    def lock_kb(self) -> Iterator[dict]:
        """Acquire an exclusive KB-wide lock for graph-wide mutations."""
        payload = self._acquire_file(self.kb_lock_path, "_kb")
        try:
            yield payload
        finally:
            self._release_file(self.kb_lock_path)

    @contextmanager
    def lock_embeddings(self, wait_seconds: float = 5.0) -> Iterator[dict]:
        """Acquire the lock of the embedding cache, waiting for other processes.

        It is only held for the file access, so waiting is short. Blocks the
        thread. Raises LockError if the lock is still taken after `wait_seconds`.
        """
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                payload = self._acquire_file(self.embeddings_lock_path, "_embeddings")
                break
            except (LockError, PermissionError):  # Windows: the file is just being deleted
                if time.monotonic() >= deadline:
                    raise
                time.sleep(_WAIT_INTERVAL_SECONDS)
        try:
            yield payload
        finally:
            self._release_file(self.embeddings_lock_path)

    def bump_revision(self) -> str:
        """Atomically write a new revision token to ``.locks/kb.rev``."""
        self.ensure_locks_dir()
        token = f"{time.time_ns()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.locks_dir), prefix=".rev.", suffix=".tmp"
        )
        try:
            os.write(fd, token.encode("utf-8"))
            os.close(fd)
            os.replace(tmp_name, str(self.revision_path))
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return token

    def read_revision(self) -> str | None:
        """Return the current revision token, or None if not yet created."""
        try:
            return self.revision_path.read_text(encoding="utf-8").strip() or None
        except (FileNotFoundError, OSError):
            return None

    def list_locks(self) -> list[dict]:
        """Sweep stale locks and return all currently active locks."""
        active: list[dict] = []
        candidates: list[Path] = []
        if self.kb_lock_path.exists():
            candidates.append(self.kb_lock_path)
        if self.embeddings_lock_path.exists():
            candidates.append(self.embeddings_lock_path)
        if self.articles_dir.is_dir():
            candidates.extend(sorted(self.articles_dir.glob("*.lock")))

        for path in candidates:
            payload = _read_lock_payload(path)
            if self._is_stale(path, payload):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            if payload is not None:
                active.append(payload)
        return active
