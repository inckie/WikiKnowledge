"""Opening and creating knowledge bases.

The rest of the application gets its storage here and does not name a backend.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from wikiknowledge.storage.base import StorageBackend
from wikiknowledge.storage.markdown_backend import MarkdownStorageBackend
from wikiknowledge.storage.serialization import parse_article
from wikiknowledge.storage.sqlite_backend import DB_FILENAME, SqliteStorageBackend


def open_storage(kb_dir: str | Path) -> StorageBackend:
    """Return the backend for a knowledge base folder. Call `initialize` before use."""
    if (Path(kb_dir) / DB_FILENAME).is_file():
        return SqliteStorageBackend(kb_dir)
    return MarkdownStorageBackend(kb_dir)


async def create_kb(kb_dir: str | Path, title: str, backend: str | None = None) -> bool:
    """Set up an empty knowledge base with an overview category.

    `backend` is "markdown" or "sqlite". By default an existing knowledge base
    keeps its own, and a new one uses markdown files. An existing knowledge base
    is left as it is. Returns whether the overview was added.

    Raises:
        ValueError: If the folder already holds a knowledge base of the other kind.
    """
    kb_dir = Path(kb_dir)
    if backend not in (None, "markdown", "sqlite"):
        raise ValueError(f"Unknown backend '{backend}'. Use 'markdown' or 'sqlite'.")

    if (kb_dir / DB_FILENAME).is_file():
        if backend == "markdown":
            raise ValueError(f"{kb_dir} already holds a SQLite knowledge base")
        return False
    if backend == "sqlite":
        await _create_sqlite_kb(kb_dir, title)
        return True

    for name in ("articles", "categories", "media"):
        (kb_dir / name).mkdir(parents=True, exist_ok=True)

    overview_path = kb_dir / "categories" / "overview.md"
    if overview_path.exists():
        return False
    overview_path.write_text(_seed_overview_content(title), encoding="utf-8")
    return True


async def _create_sqlite_kb(kb_dir: Path, title: str) -> None:
    for name in ("articles", "categories", "media"):
        folder = kb_dir / name
        if folder.is_dir() and any(folder.iterdir()):
            raise ValueError(f"{kb_dir} already holds a markdown knowledge base")

    kb_dir.mkdir(parents=True, exist_ok=True)
    storage = SqliteStorageBackend(kb_dir)
    try:
        await storage.initialize()
        overview = parse_article(_seed_overview_content(title), "overview", datetime.now(timezone.utc))
        await storage.save_article(overview)
    finally:
        storage.close()


def _seed_overview_content(title: str) -> str:
    now = datetime.now(timezone.utc).isoformat()
    return (
        f"---\n"
        f"id: overview\n"
        f"title: {json.dumps(title)}\n"
        f"type: category\n"
        f"tags:\n"
        f"  - overview\n"
        f"categories: []\n"
        f"created: {now}\n"
        f"modified: {now}\n"
        f"---\n\n"
        f"<!-- human:start -->\n"
        f"# {title}\n\n"
        f"Top-level overview for this knowledge base.\n"
        f"<!-- human:end -->\n\n"
        f"<!-- ai:start -->\n"
        f"No member articles yet.\n"
        f"<!-- ai:end -->\n"
    )
