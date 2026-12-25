"""Knowledge Sources Configuration API endpoints."""

import logging
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from wikiknowledge.core.plugins.markdown_files import MarkdownFilesPlugin
from wikiknowledge.core.plugins.wikiplan import WikiPlanPlugin

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sources"])

class SourcePathUpdateRequest(BaseModel):
    path: str


class ArticleMetadataUpdateRequest(BaseModel):
    tags: list[str] = []
    categories: list[str] = []


@router.get("/sources")
async def get_sources(request: Request) -> list[dict[str, Any]]:
    """Get all configured sources and their status."""
    source_manager = request.app.state.source_manager
    return source_manager.get_status()


class PlanItemResponse(BaseModel):
    """An item of a connected WikiPlan plan."""
    id: str
    title: str
    status: str


@router.get("/plan-items", response_model=list[PlanItemResponse])
async def get_plan_items(request: Request, article: str | None = None):
    """Items of connected plans. With `article`, only those that link to it, unfinished ones first."""
    index = request.app.state.index
    await request.app.state.source_manager.refresh_plans(index)
    items = index.plan_items.values() if article is None else index.planned_here(article)
    return [PlanItemResponse(id=m.id, title=m.title, status=m.status) for m in items]


@router.put("/sources/{source_id}/path")
async def update_source_path(request: Request, source_id: str, body: SourcePathUpdateRequest):
    """Update the local override path for a source and rebuild the index."""
    source_manager = request.app.state.source_manager
    storage = getattr(request.app.state, "storage", None)
    index = getattr(request.app.state, "index", None)
    try:
        source_manager.update_source_path(source_id, body.path)
        virtual_count = None
        if storage is not None and index is not None:
            from wikiknowledge.core.index import rebuild_full_index
            virtual_count = await rebuild_full_index(index, storage, source_manager)

        status_entry = next(
            (s for s in source_manager.get_status() if s["id"] == source_id),
            None,
        )
        return {
            "status": "ok",
            "source_id": source_id,
            "path": status_entry["path"] if status_entry else body.path,
            "available": status_entry["available"] if status_entry else False,
            "virtual_articles_discovered": virtual_count,
            "source": status_entry,
        }
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Source '{source_id}' not found")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sources/{source_id}/assets/{asset_path:path}")
async def get_source_asset(request: Request, source_id: str, asset_path: str):
    """Serve a non-article file (image, diagram, PDF) of a markdown-files source, or an attachment of a plan."""
    source_manager = request.app.state.source_manager

    plugin = source_manager.plugins.get(source_id)
    if not isinstance(plugin, (MarkdownFilesPlugin, WikiPlanPlugin)):
        raise HTTPException(status_code=404, detail=f"Source '{source_id}' has no assets")

    resolved = plugin.resolve_asset(asset_path)
    if resolved is None:
        raise HTTPException(status_code=404, detail=f"Asset '{asset_path}' not found")

    headers = {"X-Content-Type-Options": "nosniff"}
    if isinstance(plugin, WikiPlanPlugin) and resolved.suffix.lower() != ".pdf":
        # Anybody can upload to a plan. Scripts in HTML or SVG files must not run as part of this site.
        # Browsers do not show a PDF inside a sandbox.
        headers["Content-Security-Policy"] = "sandbox"
    return FileResponse(resolved, headers=headers)


@router.put("/sources/{source_id}/articles/{article_id:path}/metadata")
async def update_article_metadata(
    request: Request,
    source_id: str,
    article_id: str,
    body: ArticleMetadataUpdateRequest,
):
    """
    Update tags/categories for a Google Drive virtual article.
    Changes are persisted locally and pushed to Drive on next sync
    (only effective when bidirectional=true for the source).
    """
    from wikiknowledge.core.plugins.google_drive import GoogleDrivePlugin

    source_manager = request.app.state.source_manager
    index = request.app.state.index

    plugin = source_manager.plugins.get(source_id)
    if not plugin:
        raise HTTPException(status_code=404, detail=f"Source '{source_id}' not found")
    if not isinstance(plugin, GoogleDrivePlugin):
        raise HTTPException(status_code=400, detail="Metadata updates only supported for Google Drive sources")
    if not plugin.config.get("bidirectional"):
        raise HTTPException(status_code=400, detail=f"Source '{source_id}' is not configured as bidirectional")

    try:
        plugin.update_article_metadata(article_id, body.tags, body.categories)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Article '{article_id}' not found")

    # Update in-memory index so the change is immediately visible
    meta = index.get_meta(article_id)
    if meta:
        from wikiknowledge.storage.models import ArticleMeta
        updated_meta = ArticleMeta(
            id=meta.id,
            title=meta.title,
            type=meta.type,
            source_type=meta.source_type,
            tags=body.tags,
            categories=body.categories,
            created=meta.created,
            modified=meta.modified,
        )
        index._all_meta[article_id] = updated_meta

    return {"status": "ok", "article_id": article_id, "tags": body.tags, "categories": body.categories}


@router.post("/sources/rescan")
async def rescan_sources(request: Request):
    """Re-initialize sources, run sync on Drive sources, and rebuild the index."""
    rescan_start = time.perf_counter()
    logger.info("[sources/rescan] Starting sources rescan...")

    source_manager = request.app.state.source_manager
    storage = request.app.state.storage
    index = request.app.state.index

    # Re-initialize to pick up any config changes
    t0 = time.perf_counter()
    await source_manager.initialize()
    init_duration = time.perf_counter() - t0

    # Run sync on all Google Drive plugins (fetches new/changed docs)
    t0 = time.perf_counter()
    sync_results = await source_manager.sync_all()
    sync_duration = time.perf_counter() - t0

    # Rebuild in-memory index
    t0 = time.perf_counter()
    from wikiknowledge.core.index import rebuild_full_index
    virtual_count = await rebuild_full_index(index, storage, source_manager)
    rebuild_duration = time.perf_counter() - t0

    total_duration = time.perf_counter() - rescan_start
    logger.info(
        "[sources/rescan] Rescan finished in %.3fs (init: %.3fs, sync: %.3fs, index rebuild: %.3fs, virtual articles: %d)",
        total_duration, init_duration, sync_duration, rebuild_duration, virtual_count,
    )

    return {
        "status": "ok",
        "virtual_articles_discovered": virtual_count,
        "sync_results": sync_results,
        "duration_seconds": round(total_duration, 3),
        "timing": {
            "initialize_seconds": round(init_duration, 3),
            "sync_seconds": round(sync_duration, 3),
            "index_rebuild_seconds": round(rebuild_duration, 3),
            "total_seconds": round(total_duration, 3),
        },
    }