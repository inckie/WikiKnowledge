"""Hybrid Search

:wk-id: hybrid-search
:wk-tags: search, embeddings, ranking, python
:wk-categories: system-architecture

Combines keyword search with the [[src:wikiknowledge/embedding-search-service|Embedding Search Service]]. The web UI, `GET /api/search` and the MCP `search` tool all use it, so people and agents get the same ranking. How scores are combined is described in [[embedding-search]].

Without a ready semantic index it returns the plain keyword ranking.
"""

from __future__ import annotations

from dataclasses import dataclass

from wikiknowledge.core.text_search import lexical_search
from wikiknowledge.storage.models import ArticleMeta


@dataclass
class SearchResult:
    meta: ArticleMeta
    match_type: str  # "lexical", "semantic" or "hybrid" (both)
    score: float
    snippet: str


async def hybrid_search(
    query: str, storage, index, source_manager, embedding_service=None
) -> tuple[list[SearchResult], bool]:
    """Return (results, partial), best first.

    `partial` is True when no article contains every word of the query.
    """
    hits, partial = await lexical_search(query, storage, index, source_manager)
    if not embedding_service or not embedding_service.enabled or embedding_service.status != "ready":
        return [SearchResult(h.meta, "lexical", h.score, h.snippet) for h in hits], partial

    semantic = {item["id"]: item for item in embedding_service.search(query)}
    results = []
    top = hits[0].score if hits else 1.0
    for h in hits:
        sem = semantic.pop(h.meta.id, None)
        results.append(SearchResult(
            meta=h.meta,
            match_type="hybrid" if sem else "lexical",
            # Keyword matches stay above semantic-only ones; lexical rank (0..1) and semantic relevance order them
            score=1.0 + h.score / top + (sem["score"] if sem else 0.0),
            snippet=h.snippet or (sem.get("snippet") or "" if sem else ""),
        ))
    for article_id, sem in semantic.items():
        meta = index.get_meta(article_id)
        if meta:  # otherwise deleted or renamed since the last update of the semantic index
            results.append(SearchResult(meta, "semantic", sem["score"], sem.get("snippet") or ""))

    results.sort(key=lambda r: (-r.score, r.meta.title.lower()))
    return results, partial
