"""SQLite Storage Backend

:wk-id: sqlite-storage
:wk-tags: python, sqlite, storage, persistence, multiuser
:wk-categories: system-architecture

The SqliteStorageBackend keeps a whole knowledge base in one `kb.sqlite` file, with the history of every article and resource. It suits stand-alone knowledge bases that several agents edit through one server. Knowledge bases that live next to source code are better off with the [[src:wikiknowledge/markdown-storage|markdown backend]].

## Creating One

```
uv run python -m wikiknowledge.tools.kbctl init MyKB D:/path/to/MyKB --sqlite
```

or, for an agent, `init_kb(path, backend="sqlite")`. Settings, sources, caches and lock files stay in the folder next to `kb.sqlite`. While the database is open, SQLite keeps two more files there, `kb.sqlite-wal` and `kb.sqlite-shm`. The folder has to be on a local disk, because this mode of SQLite does not work over a network share.

## Layout

Articles and resources are stored in a [[src:wikiknowledge/sqlite-revision-store|revision store]] under the same paths and in the same text form that the markdown backend uses for files, such as `articles/<id>.md` and `media/<filename>.meta`. That text is the source of truth. These tables are derived from it in the same transaction:

| Table | Contents |
|-------|----------|
| `article` | ID, title, type and times of each live article, with a unique ID |
| `article_tag` | One row per article and tag, indexed by tag |
| `article_category` | One row per article and category ID, indexed by category. The category article does not have to exist |
| `resource` | ID and file name of each live resource, both unique |

A database that has no such tables yet, for example one written by [[src:wikiknowledge/git-history-import|the git import]], gets them when it is opened. An article that does not parse, or whose ID is already taken, has no row and is reported in `load_errors`.

## History

The web UI shows it under History and Deleted Articles, and the MCP server adds tools for it. Only articles can be viewed and restored this way so far. The history of resources is stored too, but only `RevisionStore` can read it.

## Parallel Edits

An article read from this backend carries its revision number, and saving it fails with `EditConflictError` if another process has saved a newer one. Renaming keeps the GUID and the history. Creating an article with the ID of a deleted one starts a new history, and the deleted one can still be brought back under its own GUID once the ID is free.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from wikiknowledge.core.parser import extract_wiki_links
from wikiknowledge.storage.base import (
    EditConflictError,
    IndexSnapshot,
    StorageBackend,
    edit_author,
)
from wikiknowledge.storage.models import (
    Article,
    ArticleMeta,
    ArticleRevision,
    ArticleType,
    DeletedArticle,
    Resource,
    ResourceMeta,
    WikiLink,
)
from wikiknowledge.storage.revision_store import Changeset, ConflictError, Node, RevisionStore
from wikiknowledge.storage.serialization import (
    parse_article,
    parse_resource_meta,
    serialize_article,
    serialize_resource_meta,
)

DB_FILENAME = "kb.sqlite"

_FOLDERS = {ArticleType.LEAF: "articles", ArticleType.CATEGORY: "categories"}

_SCHEMA = """
CREATE TABLE article (
    node_id    INTEGER PRIMARY KEY REFERENCES node(id),
    article_id TEXT NOT NULL UNIQUE,
    title      TEXT NOT NULL,
    type       TEXT NOT NULL,
    created    TEXT NOT NULL,
    modified   TEXT NOT NULL
);
CREATE TABLE article_tag (
    node_id INTEGER NOT NULL REFERENCES article(node_id) ON DELETE CASCADE,
    tag     TEXT NOT NULL,
    UNIQUE (node_id, tag)
);
CREATE INDEX article_tag_tag ON article_tag(tag);
CREATE TABLE article_category (
    node_id     INTEGER NOT NULL REFERENCES article(node_id) ON DELETE CASCADE,
    category_id TEXT NOT NULL,
    UNIQUE (node_id, category_id)
);
CREATE INDEX article_category_category ON article_category(category_id);
CREATE TABLE resource (
    node_id     INTEGER PRIMARY KEY REFERENCES node(id),
    resource_id TEXT NOT NULL UNIQUE,
    filename    TEXT NOT NULL UNIQUE
);
"""


def _is_article_path(path: str) -> bool:
    folder, _, name = path.partition("/")
    return folder in _FOLDERS.values() and name.endswith(".md")


def _is_resource_meta_path(path: str) -> bool:
    return path.startswith("media/") and path.endswith(".meta")


class SqliteStorageBackend(StorageBackend):
    """Storage backend that keeps articles, resources and their history in SQLite."""

    has_history = True

    def __init__(self, knowledge_dir: str | Path) -> None:
        super().__init__(knowledge_dir)
        self.store = RevisionStore(self.knowledge_dir / DB_FILENAME)
        self.db = self.store.db
        self._changeset: Optional[Changeset] = None

    def close(self) -> None:
        self.store.close()

    # --- Startup ---

    async def initialize(self) -> None:
        """Create the derived tables if they are missing and collect load errors."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            exists = self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'article'"
            ).fetchone()
            if not exists:
                for statement in _SCHEMA.split(";\n"):
                    self.db.execute(statement)
            self._index_missing()
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def _index_missing(self) -> None:
        """Index live nodes that have no row yet. What fails is a load error."""
        self.load_errors.clear()
        rows = self.db.execute(
            """SELECT id, path, text FROM node
               WHERE deleted = 0
                 AND id NOT IN (SELECT node_id FROM article)
                 AND id NOT IN (SELECT node_id FROM resource)
               ORDER BY path"""
        ).fetchall()
        for node_id, path, text in rows:
            if not (_is_article_path(path) or _is_resource_meta_path(path)):
                continue
            try:
                if text is None:
                    raise ValueError("not a text file")
                if _is_article_path(path):
                    meta = self._parse_article(node_id, path, text).meta
                    if self._article_node(meta.id):
                        raise ValueError(f"duplicate article id '{meta.id}'")
                    self._index_article(node_id, meta)
                else:
                    meta = parse_resource_meta(text, path.removeprefix("media/"))
                    if self._resource_row(meta.id):
                        raise ValueError(f"duplicate resource id '{meta.id}'")
                    self._index_resource(node_id, meta)
            except Exception as e:
                self.load_errors[path] = str(e).splitlines()[0]

    async def index_snapshot(self) -> IndexSnapshot:
        with self.store.snapshot():
            articles = {a.id: a for a in self._all_articles()}
            resources = {m.id: m for m in self._all_resource_metas()}
        return IndexSnapshot(
            articles={a_id: a.meta for a_id, a in articles.items()},
            links={a_id: extract_wiki_links(a_id, a.content) for a_id, a in articles.items()},
            resources=resources,
            resource_links={
                r_id: [WikiLink(source_id=r_id, target_id=target) for target in meta.related]
                for r_id, meta in resources.items()
                if meta.related
            },
        )

    # --- Grouping changes ---

    @contextmanager
    def transaction(self, message: str) -> Iterator[Changeset]:
        if self._changeset is not None:
            yield self._changeset
            return
        with self.store.changeset(edit_author.get(), message) as changeset:
            self._changeset = changeset
            try:
                yield changeset
            finally:
                self._changeset = None

    # --- Article CRUD ---

    async def get_article(self, article_id: str) -> Article:
        with self.store.snapshot():
            node = self._existing_article_node(article_id)
            article = self._parse_node(node)
        article.revision = node.rev
        return article

    async def article_exists(self, article_id: str) -> bool:
        return self._article_node(article_id) is not None

    async def list_articles(
        self, article_type: Optional[ArticleType] = None
    ) -> list[ArticleMeta]:
        if article_type is None:
            return self._metas("")
        return self._metas("WHERE type = ?", article_type.value)

    async def save_article(self, article: Article) -> ArticleMeta:
        return self._save_article(article.id, article, f"Save {article.id}")

    async def rename_article(self, old_id: str, article: Article) -> ArticleMeta:
        self._existing_article_node(old_id)
        return self._save_article(old_id, article, f"Rename {old_id} to {article.id}")

    async def delete_article(self, article_id: str) -> None:
        with self.transaction(f"Delete {article_id}") as changeset:
            node = self._existing_article_node(article_id)
            changeset.delete(node.guid)
            self.db.execute("DELETE FROM article WHERE node_id = ?", (node.id,))

    def _save_article(self, current_id: str, article: Article, message: str) -> ArticleMeta:
        """Save an article that is stored under `current_id`, or a new one."""
        with self.transaction(message) as changeset:
            node = self._article_node(current_id)
            if node is None and article.revision is not None:
                raise EditConflictError(current_id)

            article.meta.modified = datetime.now(timezone.utc)
            path = f"{_FOLDERS[article.meta.type]}/{article.id}.md"
            data = serialize_article(article).encode("utf-8")
            # Without a row there can still be an article that did not parse.
            node = node or self.store.find(path)
            if node is None:
                node = self.store.get_node(changeset.create(path, data))
                revision = node.rev
            else:
                try:
                    revision = changeset.write(node.guid, data, path, article.revision)
                except ConflictError:
                    raise EditConflictError(current_id) from None
            self._index_article(node.id, article.meta)
        self.load_errors.pop(path, None)
        article.revision = revision
        return article.meta

    # --- History ---

    async def get_article_history(self, article_id: str) -> list[ArticleRevision]:
        with self.store.snapshot():
            entries = self.store.history(self._existing_article_node(article_id).guid)
        revisions = []
        previous_id = None
        for entry in entries:
            id_then = Path(entry.path).stem
            # A change of the article type also moves the file.
            same_id = entry.op == "rename" and id_then == previous_id
            revisions.append(
                ArticleRevision(
                    revision=entry.rev,
                    operation="update" if same_id else entry.op,
                    article_id=id_then,
                    author=entry.author,
                    saved=datetime.fromisoformat(entry.created),
                )
            )
            previous_id = id_then
        return revisions[::-1]

    async def get_article_revision(self, article_id: str, revision: int) -> Article:
        with self.store.snapshot():
            node = self._existing_article_node(article_id)
            entry = next((e for e in self.store.history(node.guid) if e.rev == revision), None)
            if entry is None:
                raise KeyError(f"Article '{article_id}' has no revision {revision}")
            data = self.store.read(node.guid, revision)
        try:
            return parse_article(
                data.decode("utf-8"), Path(entry.path).stem, datetime.fromisoformat(entry.created)
            )
        except Exception as e:
            raise ValueError(f"Revision {revision} does not parse: {str(e).splitlines()[0]}") from e

    async def list_deleted_articles(self) -> list[DeletedArticle]:
        deleted = []
        with self.store.snapshot():
            for node in self.store.list_deleted():
                if not _is_article_path(node.path):
                    continue
                try:
                    article = self._parse_node(node)
                except Exception:
                    continue  # never was a loaded article
                last = self.store.history(node.guid)[-1]
                deleted.append(
                    DeletedArticle(
                        key=node.guid,
                        id=article.id,
                        title=article.title,
                        type=article.meta.type,
                        author=last.author,
                        deleted=datetime.fromisoformat(last.created),
                    )
                )
        return deleted

    async def undelete_article(self, key: str) -> Article:
        node = self.store.get_node(key)
        if not node.deleted or not _is_article_path(node.path):
            raise KeyError(f"No deleted article '{key}'")
        article = self._parse_node(node)
        with self.transaction(f"Restore {article.id}") as changeset:
            if self._article_node(article.id) or self.store.find(node.path):
                raise ValueError(f"Article '{article.id}' already exists")
            article.revision = changeset.restore(node.guid)
            self._index_article(node.id, article.meta)
        return article

    # --- Article Queries ---

    async def get_by_tag(self, tag: str) -> list[ArticleMeta]:
        return self._metas(
            "WHERE node_id IN (SELECT node_id FROM article_tag WHERE tag = ?)", tag
        )

    async def get_by_category(self, category_id: str) -> list[ArticleMeta]:
        return self._metas(
            "WHERE node_id IN (SELECT node_id FROM article_category WHERE category_id = ?)",
            category_id,
        )

    async def get_all_tags(self) -> dict[str, int]:
        return dict(
            self.db.execute("SELECT tag, COUNT(*) FROM article_tag GROUP BY tag ORDER BY tag")
        )

    async def get_all_categories(self) -> list[ArticleMeta]:
        return await self.list_articles(ArticleType.CATEGORY)

    async def get_leaf_sizes(self) -> dict[str, int]:
        return dict(
            self.db.execute(
                """SELECT article_id, LENGTH(CAST(text AS BLOB))
                   FROM article JOIN node ON node.id = node_id WHERE type = 'leaf'"""
            )
        )

    async def get_backlinks(self, article_id: str) -> list[WikiLink]:
        with self.store.snapshot():
            return [
                link
                for article in self._all_articles("AND instr(text, ?)", article_id)
                for link in extract_wiki_links(article.id, article.content)
                if link.target_id == article_id
            ]

    async def search(self, query: str) -> list[ArticleMeta]:
        query = query.lower()
        with self.store.snapshot():
            # The title and tags are part of the text.
            texts = self.db.execute("SELECT node_id, text FROM article JOIN node ON node.id = node_id")
            found = {node_id for node_id, text in texts if query in text.lower()}
            return [meta for node_id, meta in self._metas_by_node("") if node_id in found]

    # --- Resource CRUD ---

    async def get_resource(self, resource_id: str) -> Resource:
        with self.store.snapshot():
            meta = await self.get_resource_meta(resource_id)
            node = self.store.find(f"media/{meta.filename}")
            if node is None:
                raise KeyError(f"Resource file '{meta.filename}' not found")
            return Resource(meta=meta, data=self.store.read(node.guid))

    async def get_resource_meta(self, resource_id: str) -> ResourceMeta:
        with self.store.snapshot():
            row = self._resource_row(resource_id)
            if row is None:
                raise KeyError(f"Resource '{resource_id}' not found")
            filename = row[1]
            node = self.store.find(f"media/{filename}.meta")
            return parse_resource_meta(self.store.read(node.guid).decode("utf-8"), f"{filename}.meta")

    async def list_resources(self) -> list[ResourceMeta]:
        return sorted(self._all_resource_metas(), key=lambda m: m.title)

    async def save_resource(
        self, resource_id: str, data: bytes, meta: ResourceMeta
    ) -> ResourceMeta:
        return self._save_resource(resource_id, meta, data, f"Save resource {resource_id}")

    async def save_resource_meta(self, meta: ResourceMeta) -> ResourceMeta:
        return self._save_resource(meta.id, meta, None, f"Save resource {meta.id}")

    async def rename_resource(self, old_id: str, new_id: str) -> ResourceMeta:
        with self.transaction(f"Rename resource {old_id} to {new_id}"):
            meta = await self.get_resource_meta(old_id)
            meta.id = new_id
            meta.filename = f"{new_id}{os.path.splitext(meta.filename)[1]}"
            if self.store.find(f"media/{meta.filename}") or self._resource_row(new_id):
                raise FileExistsError(f"Resource file for '{new_id}' already exists")
            return self._save_resource(old_id, meta, None, "")

    async def delete_resource(self, resource_id: str) -> None:
        with self.transaction(f"Delete resource {resource_id}") as changeset:
            row = self._resource_row(resource_id)
            if row is None:
                raise KeyError(f"Resource '{resource_id}' not found")
            meta_node_id, filename = row
            for path in (f"media/{filename}", f"media/{filename}.meta"):
                if node := self.store.find(path):
                    changeset.delete(node.guid)
            self.db.execute("DELETE FROM resource WHERE node_id = ?", (meta_node_id,))

    def _save_resource(
        self, current_id: str, meta: ResourceMeta, data: Optional[bytes], message: str
    ) -> ResourceMeta:
        """Save a resource stored under `current_id`, or a new one.

        Without `data`, the binary content stays and only follows a new file name.
        """
        with self.transaction(message) as changeset:
            row = self._resource_row(current_id)
            old_filename = row[1] if row else meta.filename
            taken = self.db.execute(
                "SELECT resource_id FROM resource WHERE filename = ? AND resource_id != ?",
                (meta.filename, current_id),
            ).fetchone()
            if taken:
                raise ValueError(f"File name '{meta.filename}' is used by resource '{taken[0]}'")

            meta.modified = datetime.now(timezone.utc)
            old_path, path = f"media/{old_filename}", f"media/{meta.filename}"
            if data is not None:
                self._put(changeset, old_path, path, data)
            elif node := self.store.find(old_path):
                changeset.rename(node.guid, path)
            text = serialize_resource_meta(meta).encode("utf-8")
            meta_node = self._put(changeset, f"{old_path}.meta", f"{path}.meta", text)
            self._index_resource(meta_node.id, meta)
        self.load_errors.pop(f"{path}.meta", None)
        return meta

    # --- Internal helpers ---

    def _put(self, changeset: Changeset, old_path: str, path: str, data: bytes) -> Node:
        """Write a file that may exist at old_path, and move it to path."""
        node = self.store.find(old_path)
        if node is None:
            return self.store.get_node(changeset.create(path, data))
        changeset.write(node.guid, data, path)
        return node

    def _article_node(self, article_id: str) -> Optional[Node]:
        row = self.db.execute(
            "SELECT guid FROM article JOIN node ON node.id = node_id WHERE article_id = ?",
            (article_id,),
        ).fetchone()
        return self.store.get_node(row[0]) if row else None

    def _existing_article_node(self, article_id: str) -> Node:
        node = self._article_node(article_id)
        if node is None:
            raise KeyError(f"Article '{article_id}' not found")
        return node

    def _parse_node(self, node: Node) -> Article:
        text = self.store.read(node.guid).decode("utf-8")
        return self._parse_article(node.id, node.path, text)

    def _resource_row(self, resource_id: str) -> Optional[tuple[int, str]]:
        """Return (node id of the .meta file, file name)."""
        return self.db.execute(
            "SELECT node_id, filename FROM resource WHERE resource_id = ?", (resource_id,)
        ).fetchone()

    def _parse_article(self, node_id: int, path: str, text: str) -> Article:
        saved = self.db.execute(
            """SELECT created FROM changeset WHERE id =
               (SELECT changeset_id FROM revision WHERE node_id = ? ORDER BY rev DESC LIMIT 1)""",
            (node_id,),
        ).fetchone()[0]
        return parse_article(text, Path(path).stem, datetime.fromisoformat(saved))

    def _all_articles(self, condition: str = "", *args) -> list[Article]:
        rows = self.db.execute(
            f"""SELECT node.id, path, text FROM article JOIN node ON node.id = node_id
                WHERE deleted = 0 {condition} ORDER BY path""",
            args,
        ).fetchall()
        return [self._parse_article(*row) for row in rows]

    def _all_resource_metas(self) -> list[ResourceMeta]:
        rows = self.db.execute(
            "SELECT text, path FROM resource JOIN node ON node.id = node_id ORDER BY path"
        ).fetchall()
        return [parse_resource_meta(text, path.removeprefix("media/")) for text, path in rows]

    def _metas(self, condition: str, *args) -> list[ArticleMeta]:
        return [meta for _, meta in self._metas_by_node(condition, *args)]

    def _metas_by_node(self, condition: str, *args) -> list[tuple[int, ArticleMeta]]:
        """Build metadata from the derived tables, sorted by title."""
        with self.store.snapshot():
            rows = self.db.execute(
                f"""SELECT node_id, article_id, title, type, created, modified
                    FROM article {condition} ORDER BY title""",
                args,
            ).fetchall()
            tags: dict[int, list[str]] = {}
            for node_id, tag in self.db.execute("SELECT node_id, tag FROM article_tag ORDER BY rowid"):
                tags.setdefault(node_id, []).append(tag)
            categories: dict[int, list[str]] = {}
            for node_id, category in self.db.execute(
                "SELECT node_id, category_id FROM article_category ORDER BY rowid"
            ):
                categories.setdefault(node_id, []).append(category)
        return [
            (node_id, ArticleMeta(
                id=article_id,
                title=title,
                type=ArticleType(article_type),
                tags=tags.get(node_id, []),
                categories=categories.get(node_id, []),
                created=datetime.fromisoformat(created),
                modified=datetime.fromisoformat(modified),
            ))
            for node_id, article_id, title, article_type, created, modified in rows
        ]

    def _index_article(self, node_id: int, meta: ArticleMeta) -> None:
        self.db.execute("DELETE FROM article WHERE node_id = ?", (node_id,))
        self.db.execute(
            "INSERT INTO article VALUES (?, ?, ?, ?, ?, ?)",
            (
                node_id, meta.id, meta.title, meta.type.value,
                meta.created.isoformat(), meta.modified.isoformat(),
            ),
        )
        self.db.executemany(
            "INSERT OR IGNORE INTO article_tag VALUES (?, ?)", [(node_id, t) for t in meta.tags]
        )
        self.db.executemany(
            "INSERT OR IGNORE INTO article_category VALUES (?, ?)",
            [(node_id, c) for c in meta.categories],
        )

    def _index_resource(self, node_id: int, meta: ResourceMeta) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO resource VALUES (?, ?, ?)", (node_id, meta.id, meta.filename)
        )
