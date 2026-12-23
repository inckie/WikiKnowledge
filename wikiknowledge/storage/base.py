"""Storage Abstraction Layer

:wk-id: storage-abstraction
:wk-tags: architecture, storage, abstraction, backend, python
:wk-categories: system-architecture

The storage abstraction layer provides a uniform interface for reading, writing, and querying articles regardless of the underlying storage mechanism. Articles are kept as markdown files on disk or in a SQLite database, and other backends can be added without changing the rest of the system.

The REST API, the MCP tools and the index use only this interface. `open_storage(kb_dir)` in `wikiknowledge/storage/factory.py` is the one place that picks a backend, and `create_kb(kb_dir, title)` next to it sets up an empty knowledge base.

## Abstract Interface

The `StorageBackend` base class defines the contract. Every backend also has two attributes:

- `knowledge_dir` — the local folder of the knowledge base. Settings, sources, caches and lock files stay in it even when the articles are stored elsewhere
- `load_errors` — articles and resources that could not be parsed, with the reason, for `kb_health`

### Startup

| Method | Description |
|--------|-------------|
| `initialize()` | Load what the backend needs before it can answer. Calling it again reloads the knowledge base |
| `index_snapshot()` | Metadata and outgoing links of all articles and resources, from which the [[src:wikiknowledge/in-memory-index|in-memory-index]] is built |

### CRUD Operations

| Method | Description |
|--------|-------------|
| `get_article(id)` | Retrieve a single article by its unique ID |
| `list_articles(type?)` | List all articles, optionally filtered by [[markdown-frontmatter|type]] (leaf or category) |
| `article_exists(id)` | Check for an article without reading it |
| `save_article(article)` | Create or update an article, writing both frontmatter and content |
| `rename_article(old_id, article)` | Save an article under the new ID it carries and remove the old one. Links in other articles are updated by the caller |
| `delete_article(id)` | Remove an article from storage |

### Query Operations

| Method | Description |
|--------|-------------|
| `get_by_tag(tag)` | Find all articles with a given tag |
| `get_by_category(category_id)` | Find all articles in a given category |
| `get_all_tags()` | List every unique tag across all articles |
| `get_all_categories()` | List all category-type articles |
| `get_backlinks(id)` | Find all articles that link to the given article via [[wiki-link-syntax|wiki links]] |
| `get_leaf_sizes()` | Stored size of each leaf article in bytes |

### Resource CRUD Operations

| Method | Description |
|--------|-------------|
| `get_resource(id)` | Retrieve a full resource (metadata + binary data) by its unique ID |
| `get_resource_meta(id)` | Retrieve only the metadata (`ResourceMeta`) for a resource |
| `list_resources()` | List metadata for all binary/media resources |
| `save_resource(id, data, meta)` | Create or update a resource file and its YAML `.meta` sidecar |
| `save_resource_meta(meta)` | Update the metadata without touching the binary data |
| `rename_resource(old_id, new_id)` | Rename a resource and its file |
| `delete_resource(id)` | Remove a resource file and its sidecar from storage |

### History (optional)

A backend that keeps history sets `has_history` and implements these. The others raise `HistoryNotSupportedError`, and the UI and MCP server leave the history features out.

| Method | Description |
|--------|-------------|
| `get_article_history(id)` | All revisions of an article with author and time, latest first |
| `get_article_revision(id, revision)` | The article as it was in a revision |
| `list_deleted_articles()` | Deleted articles, latest first |
| `undelete_article(key)` | Bring back a deleted article with its history |

`wikiknowledge/core/history.py` builds diffs and the restore of an old revision on top of these. A restore is saved as a new revision, so it can be undone as well.

### Changes by Several Clients

- `transaction(message)` groups changes so that they are saved together or not at all. Renaming an article uses it for the link updates in other articles. The markdown backend saves each file on its own
- `EditConflictError` means that an edit started from an outdated version. `load_for_edit()` in `wikiknowledge/core/article_content.py` raises it when the `base_modified` time sent by a client is not the current `modified` time, and a backend with revisions also checks inside its own transaction
- `edit_author` names the client that makes the change

## Choosing a Backend

A knowledge base is always a folder. If it holds a `kb.sqlite` file, `open_storage` returns the [[src:wikiknowledge/sqlite-storage|SQLite backend]], otherwise the markdown backend. Markdown is the default for new knowledge bases, and it fits those that live next to source code in git. SQLite fits stand-alone ones that several agents edit through one server.

## Markdown Backend

The `MarkdownStorageBackend` is the default implementation. It maps directly to the filesystem:

```
knowledge/
├── articles/          # type: "leaf"
│   ├── article-one.md
│   └── article-two.md
├── categories/        # type: "category"
│   ├── cat-one.md
│   └── cat-two.md
└── media/             # binary resources + sidecars
    ├── my-image.png
    └── my-image.png.meta
```

### File ↔ Article / Resource Mapping

- The **filename** (without `.md`) must match the article's `id` field in [[markdown-frontmatter|frontmatter]]
- **Leaf articles** live in `knowledge/articles/`
- **Category articles** live in `knowledge/categories/`
- The `type` field in frontmatter determines which directory an article is written to
- **Media resources** live in `knowledge/media/` as raw binary files (`.png`, `.svg`, `.mp3`) alongside YAML sidecar metadata files (`.meta` appended after the full extension, e.g., `my-image.png.meta`). The `id` property inside the sidecar explicitly retains the full filename extension (e.g., `id: my-image.png`) to avoid collisions between different file types sharing the same base name and to match standard wiki link formats (`[[file:my-image.png]]`).

### Startup Behavior

On application startup, the markdown backend:

1. Scans both directories for `.md` files
2. Parses frontmatter from each file using `python-frontmatter`
3. Extracts [[wiki-link-syntax|wiki links]] from the body content
4. Populates an in-memory cache of `ArticleMeta` objects
5. Hands the extracted link data to the [[src:wikiknowledge/in-memory-index|in-memory-index]] for graph construction

### Write Path

When an article is saved:

1. The `modified` timestamp is updated to the current time
2. Frontmatter is serialized back to YAML
3. The full file (frontmatter + body) is written atomically (write to temp file, then rename)
4. The in-memory cache is updated
5. The [[src:wikiknowledge/in-memory-index|in-memory-index]] is notified to rebuild the affected article's links

## Design Principles

- **Files are the source of truth** — the in-memory cache is always rebuildable from disk
- **Atomic writes** — prevent corruption if the process crashes mid-save
- **Lazy content loading** — `list_articles()` returns only metadata; full content is loaded only by `get_article()`
- **No external dependencies** — the markdown backend requires only `python-frontmatter` and the standard library

## Future Backends

The abstraction is designed to support:

- **MongoDB** — frontmatter fields become document fields, content stored as a text field, categories and tags become indexed arrays
- **Git-backed** — wraps the markdown backend with automatic git commits on every save
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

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


# Name of the client that makes the current change, for backends that keep history.
edit_author: ContextVar[str] = ContextVar("edit_author", default="web")


class EditConflictError(Exception):
    """An edit started from a version that is no longer the latest."""

    def __init__(self, article_id: str) -> None:
        self.article_id = article_id
        super().__init__(
            f"'{article_id}' was changed by someone else after you read it. "
            f"Read it again and redo the edit on the latest version."
        )


class HistoryNotSupportedError(Exception):
    """The backend keeps no history."""

    def __init__(self) -> None:
        super().__init__("This knowledge base keeps no history of its own. Use git if it is in a repository.")


@dataclass
class IndexSnapshot:
    """Everything the in-memory index needs from storage, keyed by ID.

    The dicts belong to the caller, which may add to them.
    """

    articles: dict[str, ArticleMeta]
    links: dict[str, list[WikiLink]]
    resources: dict[str, ResourceMeta]
    resource_links: dict[str, list[WikiLink]]


class StorageBackend(ABC):
    """Abstract interface for article storage and retrieval.

    All storage backends must implement these methods. The interface
    supports CRUD operations, tag/category queries, and reverse-link
    lookups ("what links here"). Code outside this package must not rely
    on anything a backend has beyond it.
    """

    # Whether the methods under "History" work.
    has_history = False

    def __init__(self, knowledge_dir: str | Path) -> None:
        self.knowledge_dir = Path(knowledge_dir)
        # Items skipped by the last `initialize` because they did not parse: name → error.
        # Such an article or resource is simply absent, so links to it look broken.
        self.load_errors: dict[str, str] = {}

    # --- Startup ---

    @abstractmethod
    async def initialize(self) -> None:
        """Load the knowledge base. Calling it again reloads everything."""

    @abstractmethod
    async def index_snapshot(self) -> IndexSnapshot:
        """Return metadata and outgoing links of all articles and resources."""

    # --- Grouping changes ---

    def transaction(self, message: str) -> AbstractContextManager:
        """Save all changes made inside the `with` block together, or none of them.

        Await nothing but this backend inside the block. A backend without
        transactions saves each change on its own.
        """
        return nullcontext()

    # --- Article CRUD ---

    @abstractmethod
    async def get_article(self, article_id: str) -> Article:
        """Retrieve a single article by ID.

        Raises:
            KeyError: If the article does not exist.
        """

    @abstractmethod
    async def article_exists(self, article_id: str) -> bool:
        """Tell whether an article with this ID is loaded."""

    @abstractmethod
    async def list_articles(
        self, article_type: Optional[ArticleType] = None
    ) -> list[ArticleMeta]:
        """List all article metadata, optionally filtered by type."""

    @abstractmethod
    async def save_article(self, article: Article) -> ArticleMeta:
        """Create or update an article. Returns updated metadata.

        Raises:
            EditConflictError: If the article carries an outdated revision.
        """

    @abstractmethod
    async def rename_article(self, old_id: str, article: Article) -> ArticleMeta:
        """Save an article under its new ID and remove the old one.

        Links to the old ID in other articles are left as they are.
        """

    @abstractmethod
    async def delete_article(self, article_id: str) -> None:
        """Delete an article by ID.

        Raises:
            KeyError: If the article does not exist.
        """

    # --- History ---
    #
    # Optional: a backend that implements these sets `has_history`.

    async def get_article_history(self, article_id: str) -> list[ArticleRevision]:
        """Return all revisions of an article, latest first.

        Raises:
            KeyError: If the article does not exist.
        """
        raise HistoryNotSupportedError

    async def get_article_revision(self, article_id: str, revision: int) -> Article:
        """Return an article as it was in one of its revisions.

        Raises:
            KeyError: If the article or the revision does not exist.
            ValueError: If the text of that revision does not parse.
        """
        raise HistoryNotSupportedError

    async def list_deleted_articles(self) -> list[DeletedArticle]:
        """Return deleted articles, latest first."""
        raise HistoryNotSupportedError

    async def undelete_article(self, key: str) -> Article:
        """Bring back a deleted article with its history.

        Raises:
            KeyError: If there is no deleted article with this key.
            ValueError: If its ID is in use again.
        """
        raise HistoryNotSupportedError

    # --- Article Queries ---

    @abstractmethod
    async def get_by_tag(self, tag: str) -> list[ArticleMeta]:
        """Find all articles with a given tag."""

    @abstractmethod
    async def get_by_category(self, category_id: str) -> list[ArticleMeta]:
        """Find all articles belonging to a category."""

    @abstractmethod
    async def get_all_tags(self) -> dict[str, int]:
        """Return all tags with their usage counts."""

    @abstractmethod
    async def get_all_categories(self) -> list[ArticleMeta]:
        """Return metadata for all category-type articles."""

    @abstractmethod
    async def get_leaf_sizes(self) -> dict[str, int]:
        """Return the stored size in bytes of each leaf article."""

    # --- Reverse links ---

    @abstractmethod
    async def get_backlinks(self, article_id: str) -> list[WikiLink]:
        """Find all wiki links pointing to the given article."""

    # --- Full-text search ---

    @abstractmethod
    async def search(self, query: str) -> list[ArticleMeta]:
        """Full-text search across article titles and content."""

    # --- Resource CRUD ---

    @abstractmethod
    async def get_resource(self, resource_id: str) -> Resource:
        """Retrieve a resource (metadata + binary data) by ID.

        Raises:
            KeyError: If the resource does not exist.
        """

    @abstractmethod
    async def get_resource_meta(self, resource_id: str) -> ResourceMeta:
        """Retrieve resource metadata only.

        Raises:
            KeyError: If the resource does not exist.
        """

    @abstractmethod
    async def list_resources(self) -> list[ResourceMeta]:
        """List all resource metadata."""

    @abstractmethod
    async def save_resource(
        self, resource_id: str, data: bytes, meta: ResourceMeta
    ) -> ResourceMeta:
        """Create or update a resource. Returns updated metadata."""

    @abstractmethod
    async def save_resource_meta(self, meta: ResourceMeta) -> ResourceMeta:
        """Update resource metadata without touching the binary data."""

    @abstractmethod
    async def rename_resource(self, old_id: str, new_id: str) -> ResourceMeta:
        """Rename a resource and its file.

        Raises:
            KeyError: If the resource does not exist.
            FileExistsError: If the new name is taken.
        """

    @abstractmethod
    async def delete_resource(self, resource_id: str) -> None:
        """Delete a resource by ID.

        Raises:
            KeyError: If the resource does not exist.
        """

