"""SQLite Revision Store

:wk-id: sqlite-revision-store
:wk-tags: python, sqlite, storage, revisions, history
:wk-categories: system-architecture

SQLite store that keeps the latest version of every file as plain text and its history as reverse diff-match-patch deltas. It knows nothing about articles: the [[src:wikiknowledge/sqlite-storage|SQLite storage backend]] builds on it.

## Tables

| Table | Contents |
|-------|----------|
| `node` | One row per file that ever existed: a permanent GUID, the current path, the deleted flag and the latest content |
| `changeset` | One row per save: author, time, message and optional external id (a git commit hash). One changeset can touch many nodes |
| `revision` | One row per node per change: the operation, the path at that time, the content hash and the data that rebuilds the content |
| `blob` | Binary content, stored once per SHA-256 hash |

## Identity

History belongs to the GUID, and the path is only an attribute of it:

- **Rename** adds a revision with the new path. The GUID and the history stay the same, and `resolve()` still finds the node by its old path as long as no other live node took that path
- **Delete** sets a flag, which frees the path. The content stays in place, so a restore loses nothing
- **Create** on a freed path makes a new node with a new GUID. Continuing the deleted node is an explicit `restore`

## Reverse Deltas

The row for revision N holds what turns the content of revision N+1 back into the content of N. The latest revision needs no delta because its content is in `node`. The `encoding` column says how to rebuild:

| Encoding | Meaning |
|----------|---------|
| `head` | Latest revision, content is in `node.text` or in `blob` |
| `same` | Same content as the next revision (after a rename, delete or restore) |
| `dmp` | Compressed `diff_toDelta` output, applied to the next revision |
| `full` | Compressed full text, used when a delta would be larger and as a periodic snapshot |
| `blob` | Binary content, read from `blob` by hash |

A diff may take at most 50 ms, which keeps saves of rewritten articles fast. Every delta is applied once before it is stored, and every rebuilt text is checked against its hash. Delta offsets count Unicode code points, so a JavaScript client, which counts UTF-16 units, cannot apply them directly.

## Parallel Edits

A changeset runs in one `BEGIN IMMEDIATE` transaction, so writers queue and a failed changeset leaves no trace. A read runs in its own transaction and never sees half of a save. Passing `base_rev` to `write()`, `rename()` or `delete()` raises `ConflictError` when someone else has saved the node since that revision was read.
"""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

import diff_match_patch as dmp_module

SCHEMA_VERSION = 1

# Seconds one diff may take. On large rewrites diff-match-patch uses all the time
# it gets for a slightly smaller delta, and the save waits for it.
DIFF_TIMEOUT = 0.05

_SCHEMA = """
CREATE TABLE node (
    id        INTEGER PRIMARY KEY,
    guid      TEXT NOT NULL UNIQUE,
    path      TEXT NOT NULL,
    deleted   INTEGER NOT NULL DEFAULT 0,
    head_rev  INTEGER NOT NULL,
    hash      TEXT NOT NULL,
    text      TEXT               -- NULL when the content is binary
);
CREATE UNIQUE INDEX node_live_path ON node(path) WHERE deleted = 0;

CREATE TABLE changeset (
    id          INTEGER PRIMARY KEY,
    author      TEXT NOT NULL,
    created     TEXT NOT NULL,
    message     TEXT NOT NULL DEFAULT '',
    external_id TEXT UNIQUE
);

CREATE TABLE revision (
    node_id      INTEGER NOT NULL REFERENCES node(id),
    rev          INTEGER NOT NULL,
    changeset_id INTEGER NOT NULL REFERENCES changeset(id),
    op           TEXT NOT NULL,
    path         TEXT NOT NULL,
    hash         TEXT NOT NULL,
    encoding     TEXT NOT NULL,
    data         BLOB,
    PRIMARY KEY (node_id, rev)
) WITHOUT ROWID;
CREATE INDEX revision_path ON revision(path);
CREATE INDEX revision_changeset ON revision(changeset_id);

CREATE TABLE blob (
    hash TEXT PRIMARY KEY,
    data BLOB NOT NULL
);
"""


class ConflictError(Exception):
    """The node was changed after the revision the caller started from."""

    def __init__(self, path: str, base_rev: int, head_rev: int) -> None:
        self.path = path
        self.base_rev = base_rev
        self.head_rev = head_rev
        super().__init__(
            f"'{path}' is at revision {head_rev}, but the edit started from {base_rev}"
        )


class IntegrityError(Exception):
    """A rebuilt revision does not match its stored hash."""


@dataclass(frozen=True)
class Node:
    id: int
    guid: str
    path: str
    deleted: bool
    rev: int


@dataclass(frozen=True)
class RevisionInfo:
    rev: int
    changeset: int
    op: str
    path: str
    author: str
    created: str
    message: str


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode_text(data: bytes) -> Optional[str]:
    """Return the text, or None when the data has to be stored as binary."""
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def make_delta(source: str, target: str) -> str:
    """Return the compact diff-match-patch delta that turns source into target."""
    dmp = dmp_module.diff_match_patch()
    dmp.Diff_Timeout = DIFF_TIMEOUT
    diffs = dmp.diff_main(source, target)
    dmp.diff_cleanupEfficiency(diffs)
    return dmp.diff_toDelta(diffs)


def apply_delta(source: str, delta: str) -> str:
    dmp = dmp_module.diff_match_patch()
    return dmp.diff_text2(dmp.diff_fromDelta(source, delta))


def _encode_previous(new: str, old: str) -> tuple[str, bytes]:
    """Encode old so that it can be rebuilt from new, or on its own if smaller."""
    full = zlib.compress(old.encode("utf-8"), 9)
    delta = make_delta(new, old)
    packed = zlib.compress(delta.encode("utf-8"), 9)
    if len(packed) < len(full) and apply_delta(new, delta) == old:
        return "dmp", packed
    return "full", full


class RevisionStore:
    """Versioned files in one SQLite database."""

    def __init__(self, db_path: str | Path, snapshot_interval: int = 50) -> None:
        """Open or create the database.

        Every `snapshot_interval`-th revision of a node is kept as full text,
        which limits how many deltas a read of an old revision applies. The
        store may move between threads, but only one may use it at a time.
        """
        self.snapshot_interval = snapshot_interval
        self.db = sqlite3.connect(str(db_path), isolation_level=None, timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in _SCHEMA.split(";\n"):
                    self.db.execute(statement)
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif version != SCHEMA_VERSION:
                raise ValueError(f"Unsupported revision store version {version}")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    # --- Writing ---

    @contextmanager
    def changeset(
        self,
        author: str,
        message: str = "",
        created: Optional[str] = None,
        external_id: Optional[str] = None,
    ) -> Iterator["Changeset"]:
        """Group changes into one atomic save."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            cursor = self.db.execute(
                "INSERT INTO changeset (author, created, message, external_id) VALUES (?, ?, ?, ?)",
                (author, created or datetime.now(timezone.utc).isoformat(), message, external_id),
            )
            yield Changeset(self, cursor.lastrowid)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    # --- Finding nodes ---

    def get_node(self, guid: str) -> Node:
        row = self.db.execute(
            "SELECT id, guid, path, deleted, head_rev FROM node WHERE guid = ?", (guid,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Node '{guid}' not found")
        return Node(row[0], row[1], row[2], bool(row[3]), row[4])

    def find(self, path: str) -> Optional[Node]:
        """Find a live node by its current path."""
        row = self.db.execute(
            "SELECT guid FROM node WHERE path = ? AND deleted = 0", (path,)
        ).fetchone()
        return self.get_node(row[0]) if row else None

    def resolve(self, path: str) -> Node:
        """Find a live node by its current path, or by a path it used to have."""
        if node := self.find(path):
            return node
        row = self.db.execute(
            """SELECT n.guid FROM revision r JOIN node n ON n.id = r.node_id
               WHERE r.path = ? AND n.deleted = 0
               ORDER BY r.changeset_id DESC LIMIT 1""",
            (path,),
        ).fetchone()
        if row is None:
            raise KeyError(f"'{path}' not found")
        return self.get_node(row[0])

    def find_deleted(self, path: str) -> list[Node]:
        """Deleted nodes that had this path when they were deleted, latest first."""
        rows = self.db.execute(
            """SELECT n.guid FROM node n JOIN revision r ON r.node_id = n.id AND r.rev = n.head_rev
               WHERE n.path = ? AND n.deleted = 1 ORDER BY r.changeset_id DESC""",
            (path,),
        ).fetchall()
        return [self.get_node(row[0]) for row in rows]

    def list_deleted(self) -> list[Node]:
        """All deleted nodes, latest first."""
        rows = self.db.execute(
            """SELECT n.guid FROM node n JOIN revision r ON r.node_id = n.id AND r.rev = n.head_rev
               WHERE n.deleted = 1 ORDER BY r.changeset_id DESC, n.path"""
        ).fetchall()
        return [self.get_node(row[0]) for row in rows]

    def list_nodes(self) -> list[Node]:
        rows = self.db.execute(
            "SELECT id, guid, path, head_rev FROM node WHERE deleted = 0 ORDER BY path"
        )
        return [Node(node_id, guid, path, False, rev) for node_id, guid, path, rev in rows]

    # --- Reading ---

    def read(self, guid: str, rev: Optional[int] = None) -> bytes:
        """Return the content of a node, by default the latest."""
        with self.snapshot():
            return self._read(guid, rev)

    def _read(self, guid: str, rev: Optional[int]) -> bytes:
        row = self.db.execute(
            "SELECT id, head_rev, hash, text FROM node WHERE guid = ?", (guid,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Node '{guid}' not found")
        node_id, head_rev, head_hash, head_text = row
        if rev is None or rev == head_rev:
            return self._blob(head_hash) if head_text is None else head_text.encode("utf-8")
        if not 1 <= rev < head_rev:
            raise KeyError(f"Node '{guid}' has no revision {rev}")
        return self._rebuild(node_id, rev, head_text)

    def history(self, guid: str) -> list[RevisionInfo]:
        """All revisions of a node, oldest first, across renames and deletes."""
        rows = self.db.execute(
            """SELECT r.rev, r.changeset_id, r.op, r.path, c.author, c.created, c.message
               FROM revision r
               JOIN node n ON n.id = r.node_id
               JOIN changeset c ON c.id = r.changeset_id
               WHERE n.guid = ? ORDER BY r.rev""",
            (guid,),
        )
        return [RevisionInfo(*row) for row in rows]

    def tree(self, changeset_id: int) -> dict[str, tuple[str, int]]:
        """Map path to (guid, revision) for every file live after a changeset."""
        rows = self.db.execute(
            """SELECT r.path, n.guid, r.rev, r.op
               FROM revision r JOIN node n ON n.id = r.node_id
               JOIN (SELECT node_id, MAX(rev) AS rev FROM revision
                     WHERE changeset_id <= ? GROUP BY node_id) latest
                 ON latest.node_id = r.node_id AND latest.rev = r.rev""",
            (changeset_id,),
        )
        return {path: (guid, rev) for path, guid, rev, op in rows if op != "delete"}

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """Keep several reads consistent while other connections write."""
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN")
        try:
            yield
        finally:
            self.db.execute("COMMIT")

    def _blob(self, content_hash: str) -> bytes:
        return self.db.execute(
            "SELECT data FROM blob WHERE hash = ?", (content_hash,)
        ).fetchone()[0]

    def _rebuild(self, node_id: int, rev: int, head_text: Optional[str]) -> bytes:
        """Walk forward to the nearest complete content, then apply deltas back."""
        chain = []
        for encoding, data, content_hash in self.db.execute(
            "SELECT encoding, data, hash FROM revision WHERE node_id = ? AND rev >= ? ORDER BY rev",
            (node_id, rev),
        ):
            chain.append((encoding, data, content_hash))
            if encoding in ("full", "blob", "head"):
                break

        encoding, data, content_hash = chain.pop()
        if encoding == "full":
            text = zlib.decompress(data).decode("utf-8")
        elif encoding == "blob" or head_text is None:
            # Only `same` can follow binary content, because deltas are text to text.
            return self._blob(content_hash)
        else:
            text = head_text

        wanted = chain[0][2] if chain else content_hash
        for encoding, data, _ in reversed(chain):
            if encoding == "dmp":
                text = apply_delta(text, zlib.decompress(data).decode("utf-8"))
        result = text.encode("utf-8")
        if _hash(result) != wanted:
            raise IntegrityError(f"Revision {rev} of node {node_id} does not match its hash")
        return result


class Changeset:
    """Changes made in one transaction. Created by `RevisionStore.changeset`."""

    def __init__(self, store: RevisionStore, changeset_id: int) -> None:
        self.store = store
        self.db = store.db
        self.id = changeset_id

    def create(self, path: str, data: bytes, guid: Optional[str] = None) -> str:
        """Add a new file and return its GUID."""
        guid = guid or str(uuid.uuid4())
        content_hash = _hash(data)
        text = self._store_content(data, content_hash)
        cursor = self.db.execute(
            "INSERT INTO node (guid, path, head_rev, hash, text) VALUES (?, ?, 1, ?, ?)",
            (guid, path, content_hash, text),
        )
        self._add_head(cursor.lastrowid, 1, "create", path, content_hash)
        return guid

    def write(
        self,
        guid: str,
        data: bytes,
        path: Optional[str] = None,
        base_rev: Optional[int] = None,
    ) -> int:
        """Save new content, optionally with a new path. Returns the revision."""
        node_id, old_path, _, rev, old_hash, old_text = self._live(guid, base_rev)
        path = path or old_path
        content_hash = _hash(data)
        if content_hash == old_hash:
            return rev if path == old_path else self._advance(node_id, rev, "rename", path)

        text = self._store_content(data, content_hash)
        if old_text is None:
            encoding, packed = "blob", None
        elif text is None or rev % self.store.snapshot_interval == 0:
            encoding, packed = "full", zlib.compress(old_text.encode("utf-8"), 9)
        else:
            encoding, packed = _encode_previous(text, old_text)
        self.db.execute(
            "UPDATE revision SET encoding = ?, data = ? WHERE node_id = ? AND rev = ?",
            (encoding, packed, node_id, rev),
        )
        self.db.execute(
            "UPDATE node SET path = ?, head_rev = ?, hash = ?, text = ? WHERE id = ?",
            (path, rev + 1, content_hash, text, node_id),
        )
        self._add_head(
            node_id, rev + 1, "update" if path == old_path else "rename", path, content_hash
        )
        return rev + 1

    def rename(self, guid: str, path: str, base_rev: Optional[int] = None) -> int:
        node_id, old_path, _, rev, _, _ = self._live(guid, base_rev)
        return rev if path == old_path else self._advance(node_id, rev, "rename", path)

    def delete(self, guid: str, base_rev: Optional[int] = None) -> int:
        node_id, path, _, rev, _, _ = self._live(guid, base_rev)
        return self._advance(node_id, rev, "delete", path)

    def restore(self, guid: str, path: Optional[str] = None) -> int:
        """Bring back a deleted node, optionally at another path."""
        node_id, old_path, deleted, rev, _, _ = self._row(guid)
        if not deleted:
            raise ValueError(f"'{old_path}' is not deleted")
        return self._advance(node_id, rev, "restore", path or old_path)

    # --- Internal helpers ---

    def _row(self, guid: str) -> tuple:
        row = self.db.execute(
            "SELECT id, path, deleted, head_rev, hash, text FROM node WHERE guid = ?", (guid,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Node '{guid}' not found")
        return row

    def _live(self, guid: str, base_rev: Optional[int]) -> tuple:
        row = self._row(guid)
        _, path, deleted, rev, _, _ = row
        if base_rev is not None and base_rev != rev:
            raise ConflictError(path, base_rev, rev)
        if deleted:
            raise KeyError(f"'{path}' is deleted")
        return row

    def _store_content(self, data: bytes, content_hash: str) -> Optional[str]:
        """Return the text to keep in `node`, or put binary data in `blob`."""
        text = _decode_text(data)
        if text is None:
            self.db.execute(
                "INSERT OR IGNORE INTO blob (hash, data) VALUES (?, ?)", (content_hash, data)
            )
        return text

    def _advance(self, node_id: int, rev: int, op: str, path: str) -> int:
        """Add a revision that keeps the content."""
        self.db.execute(
            "UPDATE revision SET encoding = 'same' WHERE node_id = ? AND rev = ?", (node_id, rev)
        )
        self.db.execute(
            "UPDATE node SET path = ?, deleted = ?, head_rev = ? WHERE id = ?",
            (path, int(op == "delete"), rev + 1, node_id),
        )
        content_hash = self.db.execute(
            "SELECT hash FROM node WHERE id = ?", (node_id,)
        ).fetchone()[0]
        self._add_head(node_id, rev + 1, op, path, content_hash)
        return rev + 1

    def _add_head(self, node_id: int, rev: int, op: str, path: str, content_hash: str) -> None:
        self.db.execute(
            """INSERT INTO revision (node_id, rev, changeset_id, op, path, hash, encoding)
               VALUES (?, ?, ?, ?, ?, ?, 'head')""",
            (node_id, rev, self.id, op, path, content_hash),
        )
