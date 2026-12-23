"""Opening and creating knowledge bases.

The rest of the application gets its storage here and does not name a backend.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from wikiknowledge.storage.base import StorageBackend
from wikiknowledge.storage.markdown_backend import MarkdownStorageBackend


def open_storage(kb_dir: str | Path) -> StorageBackend:
    """Return the backend for a knowledge base folder. Call `initialize` before use."""
    return MarkdownStorageBackend(kb_dir)


def create_kb(kb_dir: str | Path, title: str) -> bool:
    """Set up an empty knowledge base with an overview category.

    An existing knowledge base is left as it is. Returns whether the overview
    was added.
    """
    kb_dir = Path(kb_dir)
    for name in ("articles", "categories", "media"):
        (kb_dir / name).mkdir(parents=True, exist_ok=True)

    overview_path = kb_dir / "categories" / "overview.md"
    if overview_path.exists():
        return False
    overview_path.write_text(_seed_overview_content(title), encoding="utf-8")
    return True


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
