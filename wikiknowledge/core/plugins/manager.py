"""SourceManager for handling Knowledge Source plugins and config."""

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Optional

from wikiknowledge.core.plugins.base import KnowledgeSourcePlugin
from wikiknowledge.core.plugins.markdown_files import MarkdownFilesPlugin
from wikiknowledge.core.plugins.source_code import SourceCodePlugin
from wikiknowledge.core.plugins.wikiplan import WikiPlanPlugin
from wikiknowledge.storage.models import ArticleMeta, WikiLink

logger = logging.getLogger(__name__)


# Plugins that read a local directory
PATH_PLUGINS = {
    "source-code": SourceCodePlugin,
    "markdown-files": MarkdownFilesPlugin,
    "wikiplan": WikiPlanPlugin,
}


class SourceManager:
    def __init__(self, kb_dir: Path | str, current_kb_name: str = "default"):
        self.kb_dir = Path(kb_dir)
        self.current_kb_name = current_kb_name
        self.sources_file = self.kb_dir / "sources.json"
        self.settings_file = self.kb_dir / ".settings" / "sources.json"
        
        self.plugins: dict[str, KnowledgeSourcePlugin] = {}

    async def initialize(self) -> None:
        """Load configurations and initialize all plugins concurrently."""
        t_init_start = time.perf_counter()
        self.plugins.clear()
        
        if not self.sources_file.exists():
            return
            
        try:
            with open(self.sources_file, "r", encoding="utf-8") as f:
                declarations = json.load(f).get("sources", {})
        except Exception as e:
            logger.error("Error reading %s: %s", self.sources_file, e)
            return
            
        settings = {}
        if self.settings_file.exists():
            try:
                with open(self.settings_file, "r", encoding="utf-8") as f:
                    settings = json.load(f)
            except Exception as e:
                logger.error("Error reading %s: %s", self.settings_file, e)

        async def _init_source(source_name: str, decl: dict) -> tuple[str, Optional[KnowledgeSourcePlugin]]:
            # Check if this source connects to the current KB
            kbs = decl.get("knowledge_bases", {"default": "self"})
            kb_alias = None
            for alias, target in kbs.items():
                if target == "self" or alias == self.current_kb_name:
                    kb_alias = alias
                    break
                    
            if not kb_alias:
                return source_name, None  # Source doesn't connect to this KB
                
            plugin_type = decl.get("type")
            source_settings = settings.get(source_name, {})
            p_start = time.perf_counter()

            try:
                if plugin_type in PATH_PLUGINS:
                    plugin = PATH_PLUGINS[plugin_type](source_name, kb_alias)

                    # Resolve path
                    actual_path = source_settings.get("path")
                    if actual_path:
                        actual_path = (self.kb_dir / actual_path).resolve()
                    elif decl.get("default_path"):
                        actual_path = (self.kb_dir / decl["default_path"]).resolve()

                    decl["path"] = str(actual_path) if actual_path else None
                    await plugin.initialize(decl)

                elif plugin_type == "google-drive":
                    # Import lazily to avoid hard dependency if not configured
                    from wikiknowledge.core.plugins.google_drive import GoogleDrivePlugin

                    plugin = GoogleDrivePlugin(source_name, kb_alias, kb_dir=self.kb_dir)

                    # Inject credentials path from machine-local settings
                    credentials_file = source_settings.get("credentials_file")
                    decl["credentials_file"] = credentials_file

                    await plugin.initialize(decl)

                else:
                    logger.warning("Unknown plugin type '%s' for source '%s'", plugin_type, source_name)
                    return source_name, None

                p_duration = time.perf_counter() - p_start
                if plugin.is_available():
                    plugin_path = getattr(plugin, "root_path", decl.get("folder_id", ""))
                    logger.info(
                        "[sources] Initialized source '%s' (%s, path: %s) in %.3fs",
                        source_name, plugin_type, plugin_path, p_duration,
                    )
                else:
                    logger.warning(
                        "[sources] Source '%s' (%s) is unavailable (checked in %.3fs)",
                        source_name, plugin_type, p_duration,
                    )
                return source_name, plugin

            except Exception as e:
                p_duration = time.perf_counter() - p_start
                logger.error("[sources] Failed to initialize source '%s' after %.3fs: %s", source_name, p_duration, e)
                return source_name, None

        # Initialize all sources concurrently
        tasks = [_init_source(name, decl) for name, decl in declarations.items()]
        results = await asyncio.gather(*tasks)
        for name, plugin in results:
            if plugin is not None:
                self.plugins[name] = plugin

        total_init = time.perf_counter() - t_init_start
        logger.info("[sources] %d source(s) initialized in %.3fs", len(self.plugins), total_init)

    async def discover_all_articles(self) -> list[ArticleMeta]:
        """Aggregate discover_articles from all available plugins concurrently."""
        available_plugins = [p for p in self.plugins.values() if p.is_available()]
        if not available_plugins:
            return []

        tasks = [plugin.discover_articles() for plugin in available_plugins]
        results = await asyncio.gather(*tasks)
        all_meta = []
        for meta_list in results:
            all_meta.extend(meta_list)
        return all_meta

    async def refresh_plans(self, index) -> None:
        """Bring the plan items in the index up to date if the files of a plan changed."""
        plans = [p for p in self.plugins.values() if isinstance(p, WikiPlanPlugin)]
        if not any([await asyncio.to_thread(p.changed) for p in plans]):
            return
        metas, links = {}, {}
        for plugin in plans:
            for meta in await plugin.discover_articles():
                metas[meta.id] = meta
                links[meta.id] = (await plugin.get_links()).get(meta.id, [])
        index.set_plan_items(metas, links)

    async def get_all_links(self) -> dict[str, list[WikiLink]]:
        """Aggregate get_links from all available plugins concurrently."""
        available_plugins = [p for p in self.plugins.values() if p.is_available()]
        if not available_plugins:
            return {}

        tasks = [plugin.get_links() for plugin in available_plugins]
        results = await asyncio.gather(*tasks)
        all_links = {}
        for links in results:
            all_links.update(links)
        return all_links

    def get_google_drive_plugin(self, article_id: str, require_bidirectional: bool = False):
        """Find the appropriate Google Drive plugin for an article."""
        from wikiknowledge.core.plugins.google_drive import GoogleDrivePlugin
        
        candidates = []
        for plugin in self.plugins.values():
            if isinstance(plugin, GoogleDrivePlugin) and plugin.is_available():
                if plugin.has_article(article_id):
                    candidates.append(plugin)
                    
        if not candidates:
            return None
            
        if require_bidirectional:
            for plugin in candidates:
                if plugin.config.get("bidirectional"):
                    return plugin
            return None
            
        # Prefer bidirectional even if not strictly required
        for plugin in candidates:
            if plugin.config.get("bidirectional"):
                return plugin
                
        return candidates[0]

    async def get_article_content(self, article_id: str) -> str:
        """Route to the appropriate plugin to get content."""
        if article_id.startswith("gdrive:"):
            # Route to the Google Drive plugin that owns this doc
            plugin = self.get_google_drive_plugin(article_id)
            if plugin:
                if not plugin.is_available():
                    raise KeyError(f"Google Drive source '{plugin.source_name}' is currently disconnected")
                return await plugin.get_article_content(article_id)
            raise KeyError(f"Google Drive article '{article_id}' not found in any source")

        elif article_id.startswith("src:"):
            # ID format: src:source_name/module_path
            parts = article_id[4:].split("/", 1)
            if len(parts) < 2:
                raise ValueError(f"Invalid virtual article ID: {article_id}")
                
            source_name = parts[0]
            if source_name not in self.plugins:
                raise KeyError(f"Source '{source_name}' not configured")
                
            plugin = self.plugins[source_name]
            if not plugin.is_available():
                raise KeyError(f"Source '{source_name}' is currently disconnected")
                
            return await plugin.get_article_content(article_id)

        else:
            raise ValueError(f"Not a virtual article ID: {article_id}")

    async def sync_all(self) -> dict[str, dict]:
        """
        Run sync() on all plugins that support it (e.g. Google Drive).
        Returns a dict of source_name -> sync stats.
        """
        from wikiknowledge.core.plugins.google_drive import GoogleDrivePlugin

        results = {}
        sync_start = time.perf_counter()
        syncable = [s for s, p in self.plugins.items() if isinstance(p, GoogleDrivePlugin) and p.is_available()]
        
        for source_name in syncable:
            plugin = self.plugins[source_name]
            t0 = time.perf_counter()
            try:
                stats = await plugin.sync()
                results[source_name] = stats
            except Exception as exc:
                duration = time.perf_counter() - t0
                results[source_name] = {"error": str(exc), "duration_seconds": round(duration, 3)}
                logger.error("[sources] Sync for '%s' failed after %.3fs: %s", source_name, duration, exc)

        if syncable:
            total_sync = time.perf_counter() - sync_start
            logger.info("[sources] Finished syncing %d source(s) in %.3fs", len(syncable), total_sync)

        return results

    def get_status(self) -> list[dict]:
        """Return the current status of all discovered sources."""
        from wikiknowledge.core.plugins.google_drive import GoogleDrivePlugin

        status_list = []
        for name, plugin in self.plugins.items():
            entry: dict = {
                "id": name,
                "type": plugin.__class__.__name__,
                "available": plugin.is_available(),
            }
            if hasattr(plugin, "root_path"):
                entry["path"] = str(plugin.root_path) if getattr(plugin, "config", {}).get("path") else ""
            if isinstance(plugin, GoogleDrivePlugin):
                entry["folder_id"] = plugin.config.get("folder_id")
                entry["bidirectional"] = plugin.config.get("bidirectional", False)
                # Include last_sync from manifest if available
                try:
                    manifest = plugin._read_manifest()
                    entry["last_sync"] = manifest.get("last_sync")
                    entry["article_count"] = len(manifest.get("articles", {}))
                    entry["sync_status"] = manifest.get("sync_status")
                except Exception:
                    pass
            status_list.append(entry)
        return status_list

    def update_source_path(self, source_id: str, new_path: str) -> None:
        """Update the local path for a source in .settings/sources.json and update the plugin instance."""
        if source_id not in self.plugins:
            raise KeyError(f"Source '{source_id}' is not a declared source.")

        plugin = self.plugins[source_id]
        clean_path = new_path.strip() if new_path else ""
        if len(clean_path) >= 2 and (
            (clean_path[0] == '"' and clean_path[-1] == '"')
            or (clean_path[0] == "'" and clean_path[-1] == "'")
        ):
            clean_path = clean_path[1:-1].strip()

        settings = {}
        if self.settings_file.exists():
            try:
                with open(self.settings_file, "r", encoding="utf-8") as f:
                    settings = json.load(f)
            except Exception:
                settings = {}

        if clean_path:
            if source_id not in settings:
                settings[source_id] = {}
            settings[source_id]["path"] = clean_path
            resolved = (self.kb_dir / clean_path).resolve()
            if hasattr(plugin, "root_path"):
                plugin.root_path = resolved
                plugin._available = resolved.exists() and resolved.is_dir()
            if hasattr(plugin, "config") and isinstance(plugin.config, dict):
                plugin.config["path"] = clean_path
        else:
            if source_id in settings:
                settings[source_id].pop("path", None)
                if not settings[source_id]:
                    del settings[source_id]

            # Revert to default_path from sources.json declarations
            default_path = None
            if self.sources_file.exists():
                try:
                    with open(self.sources_file, "r", encoding="utf-8") as f:
                        declarations = json.load(f).get("sources", {})
                        default_path = declarations.get(source_id, {}).get("default_path")
                except Exception:
                    pass

            if default_path:
                resolved = (self.kb_dir / default_path).resolve()
                if hasattr(plugin, "root_path"):
                    plugin.root_path = resolved
                    plugin._available = resolved.exists() and resolved.is_dir()
                if hasattr(plugin, "config") and isinstance(plugin.config, dict):
                    plugin.config["path"] = str(resolved)
            else:
                if hasattr(plugin, "root_path"):
                    plugin.root_path = Path("")
                    plugin._available = False
                if hasattr(plugin, "config") and isinstance(plugin.config, dict):
                    plugin.config["path"] = None

        # Clear cached articles/links from old path
        if hasattr(plugin, "_articles_meta") and isinstance(plugin._articles_meta, dict):
            plugin._articles_meta.clear()
        if hasattr(plugin, "_articles_content") and isinstance(plugin._articles_content, dict):
            plugin._articles_content.clear()
        if hasattr(plugin, "_links") and isinstance(plugin._links, dict):
            plugin._links.clear()
        if hasattr(plugin, "_path_to_id") and isinstance(plugin._path_to_id, dict):
            plugin._path_to_id.clear()

        # Ensure parent exists
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)

        with open(self.settings_file, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
