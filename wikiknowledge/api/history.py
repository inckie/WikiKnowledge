"""Article history API routes.

Only knowledge bases whose storage keeps history support these. The others
answer 501, and `GET /capabilities` tells the frontend in advance.
"""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from wikiknowledge.api.articles import (
    ArticleMetaResponse,
    ArticleResponse,
    _article_to_response,
    _meta_to_response,
)
from wikiknowledge.core.history import diff_revision, restore_revision
from wikiknowledge.storage.base import EditConflictError, HistoryNotSupportedError
from wikiknowledge.storage.models import ArticleRevision, DeletedArticle

router = APIRouter(tags=["history"])


class CapabilitiesResponse(BaseModel):
    """What this knowledge base supports."""
    history: bool


class DiffResponse(BaseModel):
    """Unified diff, empty if nothing changed."""
    diff: str


class RestoreRequest(BaseModel):
    """Request body for restoring an old revision."""
    base_modified: Optional[str] = None


def _http_error(error: Exception) -> HTTPException:
    if isinstance(error, HistoryNotSupportedError):
        return HTTPException(status_code=501, detail=str(error))
    if isinstance(error, KeyError):
        return HTTPException(status_code=404, detail=error.args[0])
    return HTTPException(status_code=409, detail=str(error))


_ERRORS = (HistoryNotSupportedError, KeyError, ValueError, EditConflictError)


@router.get("/capabilities", response_model=CapabilitiesResponse)
async def get_capabilities(request: Request):
    """Tell which optional features this knowledge base has."""
    return CapabilitiesResponse(history=request.app.state.storage.has_history)


@router.get("/articles/{article_id:path}/history", response_model=list[ArticleRevision])
async def get_history(request: Request, article_id: str):
    """List all revisions of an article, latest first."""
    try:
        return await request.app.state.storage.get_article_history(article_id)
    except _ERRORS as e:
        raise _http_error(e)


@router.get("/articles/{article_id:path}/history/{revision}", response_model=ArticleResponse)
async def get_revision(request: Request, article_id: str, revision: int):
    """Get an article as it was in one of its revisions."""
    try:
        article = await request.app.state.storage.get_article_revision(article_id, revision)
    except _ERRORS as e:
        raise _http_error(e)
    return _article_to_response(article)


@router.get("/articles/{article_id:path}/history/{revision}/diff", response_model=DiffResponse)
async def get_revision_diff(
    request: Request,
    article_id: str,
    revision: int,
    against: Literal["previous", "current"] = "previous",
):
    """Compare a revision with the one before it or with the current article."""
    try:
        diff = await diff_revision(request.app.state.storage, article_id, revision, against)
    except _ERRORS as e:
        raise _http_error(e)
    return DiffResponse(diff=diff)


@router.post(
    "/articles/{article_id:path}/history/{revision}/restore", response_model=ArticleMetaResponse
)
async def restore(request: Request, article_id: str, revision: int, body: RestoreRequest):
    """Save an old revision as the new current version."""
    state = request.app.state
    try:
        article = await restore_revision(
            state.storage, state.index, article_id, revision, body.base_modified
        )
    except _ERRORS as e:
        raise _http_error(e)
    return _meta_to_response(article.meta)


@router.get("/deleted-articles", response_model=list[DeletedArticle])
async def list_deleted(request: Request):
    """List deleted articles, latest first."""
    try:
        return await request.app.state.storage.list_deleted_articles()
    except _ERRORS as e:
        raise _http_error(e)


@router.post("/deleted-articles/{key}/restore", response_model=ArticleMetaResponse)
async def undelete(request: Request, key: str):
    """Bring back a deleted article with its history."""
    try:
        article = await request.app.state.storage.undelete_article(key)
    except _ERRORS as e:
        raise _http_error(e)
    request.app.state.index.rebuild_article(article.id, article.meta, article.content)
    return _meta_to_response(article.meta)
