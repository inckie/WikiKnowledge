"""Direct-on-disk, multi-KB stdio MCP server for WikiKnowledge.

Unlike ``kb_mcp`` (which starts and relays to a FastAPI/SSE instance per KB),
this entrypoint runs ``FastMCP`` directly over stdio against the local
filesystem with no ports, no HTTP server, and lazy per-KB loading.

It also lets agents discover configured knowledge bases, switch between them,
inspect active lock files, and create new knowledge bases on the fly using
the exact same on-disk format opened by the web UI (``kb_manager.py`` /
``kbctl``).

Stream discipline:
    stdout carries MCP JSON-RPC frames exclusively; all logging goes to stderr.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from wikiknowledge.core.article_content import is_virtual
from wikiknowledge.core.graph import KnowledgeGraph
from wikiknowledge.core.index import KnowledgeIndex, rebuild_full_index
from wikiknowledge.core.locks import KBLockManager
from wikiknowledge.core.plugins.manager import SourceManager
from wikiknowledge.mcp_server import create_mcp_server
from wikiknowledge.storage.markdown_backend import MarkdownStorageBackend
from wikiknowledge.tools import kbctl

logger = logging.getLogger(__name__)

_NO_ACTIVE_KB_ERROR = (
    "No knowledge base is active. Call list_kbs, use_kb, or init_kb first."
)


@dataclass
class ActiveKB:
    """One loaded knowledge base instance cached inside this stdio process."""

    kb_dir: Path
    name: str
    storage: MarkdownStorageBackend
    index: KnowledgeIndex
    graph: KnowledgeGraph
    source_manager: SourceManager
    lock_manager: KBLockManager
    loaded_rev: str | None = None


class _ComponentProxy:
    """Delegates attribute access to the currently active KB component."""

    def __init__(self, session: KBSessionManager, attr: str) -> None:
        object.__setattr__(self, "_session", session)
        object.__setattr__(self, "_attr", attr)

    def __getattr__(self, name: str) -> Any:
        active = object.__getattribute__(self, "_session").active
        if active is None:
            raise RuntimeError(_NO_ACTIVE_KB_ERROR)
        attr = object.__getattribute__(self, "_attr")
        return getattr(getattr(active, attr), name)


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


def _load_raw_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        return {"knowledge_bases": {}}
    return json.loads(config_path.read_text(encoding="utf-8"))


def _server_status(kb: kbctl.KnowledgeBase) -> str:
    if kbctl._answers_api(kb.port):
        return "running"
    if kbctl.is_listening(kb.port):
        return "starting"
    return "stopped"


def _find_config_kb_for_dir(
    config_path: Path, kb_dir: Path
) -> kbctl.KnowledgeBase | None:
    if not config_path.exists():
        return None
    try:
        kbs = kbctl.load_config(config_path)
    except Exception:
        return None

    target = kb_dir.resolve()
    for kb in kbs.values():
        resolved = (
            kb.kb_dir.resolve()
            if kb.kb_dir is not None
            else (config_path.resolve().parent / "knowledge").resolve()
        )
        if resolved == target:
            return kb
    return None


class KBSessionManager:
    """Lazily opens, caches, syncs, and switches local knowledge bases."""

    def __init__(
        self,
        config_path: Path = kbctl.DEFAULT_CONFIG,
        client_name: str = "antigravity-plugin",
    ) -> None:
        self.config_path = Path(config_path)
        self.client_name = client_name
        self.active: ActiveKB | None = None
        self._cache: dict[Path, ActiveKB] = {}

    def _resolve_kb_target(self, kb: str) -> tuple[str | None, Path]:
        """Return ``(configured name or None, directory)`` for a KB name or path."""
        # Check configured KB names first.
        if self.config_path.exists():
            try:
                configured = kbctl.load_config(self.config_path)
            except Exception as e:
                logger.warning("Failed to read %s: %s", self.config_path, e)
                configured = {}
            if kb in configured:
                entry = configured[kb]
                if entry.kb_dir is not None:
                    return entry.name, entry.kb_dir.resolve()
                return (
                    entry.name,
                    (self.config_path.resolve().parent / "knowledge").resolve(),
                )

        path = Path(kb).expanduser().resolve()
        registered = _find_config_kb_for_dir(self.config_path, path)
        return (registered.name if registered else None), path

    async def _initialize_kb(self, active: ActiveKB) -> None:
        await asyncio.gather(
            active.storage.initialize(),
            active.source_manager.initialize(),
        )
        await rebuild_full_index(active.index, active.storage, active.source_manager)
        active.loaded_rev = active.lock_manager.read_revision()

    async def sync_if_changed(self, target: ActiveKB | None = None) -> bool:
        """Reload the KB from disk if its lock revision marker changed."""
        current = target or self.active
        if current is None:
            return False
        disk_rev = current.lock_manager.read_revision()
        if disk_rev != current.loaded_rev:
            await self._initialize_kb(current)
            return True
        return False

    async def open_kb(self, kb_dir: Path, name: str | None = None) -> tuple[ActiveKB, bool]:
        """Open (or reuse cached) KB at ``kb_dir`` and make it active.

        Returns ``(active_kb, reloaded)``.
        """
        resolved = kb_dir.resolve()
        if not resolved.is_dir():
            raise FileNotFoundError(f"Knowledge base directory does not exist: {resolved}")

        reloaded = False
        if resolved in self._cache:
            active = self._cache[resolved]
            reloaded = await self.sync_if_changed(active)
            if name:
                active.name = name
        else:
            storage = MarkdownStorageBackend(resolved)
            index = KnowledgeIndex()
            graph = KnowledgeGraph(index)
            source_manager = SourceManager(resolved)
            lock_manager = KBLockManager(resolved, client=self.client_name)
            active = ActiveKB(
                kb_dir=resolved,
                name=name or resolved.name,
                storage=storage,
                index=index,
                graph=graph,
                source_manager=source_manager,
                lock_manager=lock_manager,
            )
            await self._initialize_kb(active)
            self._cache[resolved] = active
            reloaded = True

        self.active = active
        return active, reloaded

    async def use_kb(self, kb: str) -> tuple[ActiveKB, bool, str | None]:
        """Switch to a configured KB name or directory path."""
        name, resolved = self._resolve_kb_target(kb)
        active, reloaded = await self.open_kb(resolved, name=name)

        warning = None
        cfg_kb = _find_config_kb_for_dir(self.config_path, resolved)
        if cfg_kb is not None:
            status = _server_status(cfg_kb)
            if status in ("running", "starting"):
                warning = (
                    f"Note: Web server '{cfg_kb.name}' is currently {status} on port "
                    f"{cfg_kb.port} ({kbctl.base_url(cfg_kb.port)}). Writes use "
                    f"lock files and bump .locks/kb.rev, but the web UI may need "
                    f"a refresh/rescan to see direct-disk edits."
                )
        return active, reloaded, warning

    def list_kbs(self) -> list[dict[str, Any]]:
        """List configured KBs (and active ad-hoc KB if not in config.json)."""
        entries: list[dict[str, Any]] = []
        active_dir = self.active.kb_dir.resolve() if self.active else None
        seen_dirs: set[Path] = set()

        if self.config_path.exists():
            try:
                configured = kbctl.load_config(self.config_path)
            except Exception as e:
                logger.warning("Failed to read %s: %s", self.config_path, e)
                configured = {}

            for kb in configured.values():
                resolved = (
                    kb.kb_dir.resolve()
                    if kb.kb_dir is not None
                    else (self.config_path.resolve().parent / "knowledge").resolve()
                )
                seen_dirs.add(resolved)
                entries.append(
                    {
                        "name": kb.name,
                        "kb_dir": str(resolved),
                        "port": kb.port,
                        "exists": resolved.is_dir(),
                        "server_status": _server_status(kb),
                        "active": active_dir == resolved,
                        "registered": True,
                    }
                )

        if self.active and active_dir not in seen_dirs:
            entries.append(
                {
                    "name": self.active.name,
                    "kb_dir": str(active_dir),
                    "port": None,
                    "exists": active_dir.is_dir(),
                    "server_status": "stopped",
                    "active": True,
                    "registered": False,
                }
            )

        return entries

    def _register_in_config(self, name: str, kb_dir: Path) -> int:
        raw = _load_raw_config(self.config_path)
        kbs_dict = raw.setdefault("knowledge_bases", {})

        # If already registered by path, keep existing port/name.
        target = kb_dir.resolve()
        base = self.config_path.resolve().parent
        for existing_name, entry in kbs_dict.items():
            raw_dir = entry.get("kb_dir") or ""
            existing_resolved = (base / raw_dir).resolve() if raw_dir else (base / "knowledge").resolve()
            if existing_resolved == target:
                return int(entry["port"])

        existing_ports = [
            int(entry["port"])
            for entry in kbs_dict.values()
            if "port" in entry
        ]
        next_port = max(existing_ports, default=8000) + 1

        # Avoid clobbering an unrelated entry with the same name.
        final_name = name
        suffix = 2
        while final_name in kbs_dict:
            final_name = f"{name}-{suffix}"
            suffix += 1

        kbs_dict[final_name] = {
            "kb_dir": str(target),
            "port": next_port,
        }
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        return next_port

    async def init_kb(
        self,
        path: str,
        name: str | None = None,
        title: str | None = None,
        register: bool = False,
    ) -> tuple[ActiveKB, bool, int | None]:
        """Create a new WikiKnowledge directory structure, seed overview, and activate it."""
        kb_dir = Path(path).expanduser().resolve()
        (kb_dir / "articles").mkdir(parents=True, exist_ok=True)
        (kb_dir / "categories").mkdir(parents=True, exist_ok=True)
        (kb_dir / "media").mkdir(parents=True, exist_ok=True)
        KBLockManager(kb_dir, client=self.client_name).ensure_locks_dir()

        overview_path = kb_dir / "categories" / "overview.md"
        kb_name = name or kb_dir.name
        kb_title = title or f"{kb_name} Knowledge Base"
        seeded = False
        if not overview_path.exists():
            overview_path.write_text(_seed_overview_content(kb_title), encoding="utf-8")
            seeded = True

        registered_port: int | None = None
        if register:
            registered_port = self._register_in_config(kb_name, kb_dir)

        # config.json may hold a different name (already registered, or suffixed).
        registered = _find_config_kb_for_dir(self.config_path, kb_dir)
        active, _ = await self.open_kb(kb_dir, name=registered.name if registered else name)
        return active, seeded, registered_port


def create_stdio_mcp_server(
    session: KBSessionManager | None = None,
    config_path: Path = kbctl.DEFAULT_CONFIG,
    client_name: str = "antigravity-plugin",
) -> tuple[FastMCP, KBSessionManager]:
    """Create a multi-KB direct-disk FastMCP server with lifecycle tools."""
    mgr = session or KBSessionManager(config_path=config_path, client_name=client_name)
    mcp = create_mcp_server(
        storage=_ComponentProxy(mgr, "storage"),
        index=_ComponentProxy(mgr, "index"),
        graph=_ComponentProxy(mgr, "graph"),
        source_manager=_ComponentProxy(mgr, "source_manager"),
        client_name=client_name,
    )

    @mcp.tool()
    async def list_kbs() -> str:
        """List configured WikiKnowledge knowledge bases, their disk status, web server status, and which one is active."""
        entries = mgr.list_kbs()
        if not entries:
            return (
                "No knowledge bases configured yet. "
                "Call init_kb(path) to create one or use_kb(path) to open an existing directory."
            )

        lines = [f"Found {len(entries)} knowledge base(s):\n"]
        for entry in entries:
            marker = " [ACTIVE]" if entry["active"] else ""
            port = f"port={entry['port']}" if entry["port"] is not None else "unregistered"
            exists = "ok" if entry["exists"] else "missing"
            lines.append(
                f"- {entry['name']}{marker}: {entry['kb_dir']} "
                f"({port}, dir={exists}, server={entry['server_status']})"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def use_kb(kb: str) -> str:
        """Open and activate a knowledge base by configured name or filesystem directory path."""
        try:
            active, reloaded, warning = await mgr.use_kb(kb)
        except Exception as e:
            return f"Error opening knowledge base '{kb}': {e}"

        count = len(active.index._all_meta)
        from_sources = sum(is_virtual(aid) for aid in active.index._all_meta)
        breakdown = (
            f": {count - from_sources} native, {from_sources} from sources"
            if from_sources
            else ""
        )
        state = "loaded/reloaded" if reloaded else "already current (cached)"
        msg = (
            f"Active knowledge base: '{active.name}' at {active.kb_dir} "
            f"({count} article(s){breakdown}, {state})."
        )
        if warning:
            msg += f"\n{warning}"
        return msg

    @mcp.tool()
    async def init_kb(
        path: str,
        name: str | None = None,
        title: str | None = None,
        register: bool = False,
    ) -> str:
        """Create a new WikiKnowledge knowledge base on disk, seed categories/overview.md, and activate it.

        Args:
            path: Target directory path for the knowledge base (e.g., '<workspace>/.agents/knowledge').
            name: Optional short name for the KB (defaults to directory name).
            title: Optional title for the seeded overview article.
            register: If True, also add an entry to config.json with the next free port for web UI access.
        """
        try:
            active, seeded, port = await mgr.init_kb(
                path=path, name=name, title=title, register=register
            )
        except Exception as e:
            return f"Error initializing knowledge base at '{path}': {e}"

        parts = [f"Initialized and activated knowledge base '{active.name}' at {active.kb_dir}."]
        parts.append(
            "Seeded categories/overview.md." if seeded else "Kept existing categories/overview.md."
        )
        if port is not None:
            parts.append(f"Registered in {mgr.config_path} on port {port}.")
        return " ".join(parts)

    @mcp.tool()
    async def kb_locks() -> str:
        """List active write lock files in the currently active knowledge base."""
        if mgr.active is None:
            return _NO_ACTIVE_KB_ERROR
        locks = mgr.active.lock_manager.list_locks()
        if not locks:
            return f"No active locks in '{mgr.active.name}'."

        lines = [f"Active locks in '{mgr.active.name}' ({len(locks)}):\n"]
        for lock in locks:
            lines.append(
                f"- {lock.get('target', '?')}: client={lock.get('client', 'unknown')} "
                f"pid={lock.get('pid', '?')} since={lock.get('acquired_at', 'unknown')}"
            )
        return "\n".join(lines)

    return mcp, mgr


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="wikiknowledge-mcp",
        description="Run WikiKnowledge direct-disk multi-KB stdio MCP server.",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--kb", type=str, help="Configured KB name to preload on startup.")
    group.add_argument("--kb-dir", type=str, help="Filesystem KB directory to preload on startup.")
    parser.add_argument(
        "--config",
        type=Path,
        default=kbctl.DEFAULT_CONFIG,
        help="Path to WikiKnowledge config.json.",
    )
    parser.add_argument(
        "--client",
        type=str,
        default="antigravity-plugin",
        help="Client identifier recorded in lock files.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # FastMCP owns stdout for JSON-RPC frames; keep all logs on stderr.
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )
    args = parse_args(argv)
    mcp, mgr = create_stdio_mcp_server(
        config_path=args.config,
        client_name=args.client,
    )

    preload = args.kb_dir or args.kb
    if preload:
        try:
            asyncio.run(mgr.use_kb(preload))
        except Exception as e:
            logger.error("Failed to preload knowledge base %r: %s", preload, e)
            return 1

    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
