"""Embedding Search Service

:wk-id: embedding-search-service
:wk-tags: architecture, embeddings, search, model2vec, vector, python
:wk-categories: system-architecture

The Embedding Search Service provides fast semantic search across WikiKnowledge articles using lightweight static embeddings (Model2Vec). It indexes all reachable wiki content (native markdown and virtual plugin articles) without blocking the FastAPI event loop.

## Following Edits

The service listens to the [[src:wikiknowledge/in-memory-index|in-memory index]] and updates its own index about a second after an article is saved, renamed, deleted or restored. An update chunks all articles again but only computes vectors for chunks whose text is new, so its cost is close to that of one keyword search. Edits that arrive close together share one update, and searches keep using the previous index until the new one is ready.

The same update runs after a cached index is loaded, which picks up articles that changed while the server was not running. A full rebuild computes every vector again and is only needed after a failed build.

## Several Processes

A web server and any number of stdio MCP servers can serve the same knowledge base. Each keeps its own index in memory and shares the cache on disk. Reading and writing the cache takes a lock in `.locks/`, like article edits do, but waits for it instead of failing. The lock is not held while vectors are computed.

The last process to write wins. That is safe because a loaded cache is always compared with the articles first.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from wikiknowledge.core.article_content import collect_article_texts
from wikiknowledge.core.locks import KBLockManager, LockError

logger = logging.getLogger(__name__)

DEFAULT_MODEL_NAME = "minishlab/potion-base-8M"
DEFAULT_CONFIG = {
    "enabled": False,
    "model_name": DEFAULT_MODEL_NAME,
    "min_score": 0.20,
    "top_k": 30,
}

# Seconds to wait after an edit, so that edits made close together share one update
UPDATE_DELAY = 1.0


class EmbeddingChunk:
    """Represents a chunk of an article for vector indexing."""

    def __init__(
        self,
        article_id: str,
        title: str,
        article_type: str,
        tags: list[str],
        heading: str,
        text: str,
    ):
        self.article_id = article_id
        self.title = title
        self.article_type = article_type
        self.tags = tags
        self.heading = heading
        self.text = text

    def to_dict(self) -> dict[str, Any]:
        return {
            "article_id": self.article_id,
            "title": self.title,
            "article_type": self.article_type,
            "tags": self.tags,
            "heading": self.heading,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EmbeddingChunk:
        return cls(
            article_id=data.get("article_id", ""),
            title=data.get("title", ""),
            article_type=data.get("article_type", "leaf"),
            tags=data.get("tags", []),
            heading=data.get("heading", ""),
            text=data.get("text", ""),
        )


class EmbeddingSearchService:
    """Service for managing, indexing, and querying Model2Vec embeddings."""

    def __init__(self, knowledge_dir: Path | str, client_name: str = "wikiknowledge"):
        self.knowledge_dir = Path(knowledge_dir)
        self._locks = KBLockManager(self.knowledge_dir, client=client_name)
        self.settings_file = self.knowledge_dir / ".settings" / "search_config.json"
        self.cache_dir = self.knowledge_dir / ".index" / "embeddings"

        self.config: dict[str, Any] = dict(DEFAULT_CONFIG)
        self.status: str = "idle"  # idle, indexing, ready, error
        self.last_indexed_at: Optional[str] = None
        self.last_error: Optional[str] = None

        self._model = None
        self._chunks: list[EmbeddingChunk] = []
        self._matrix: Optional[np.ndarray] = None
        self._indexing_lock = asyncio.Lock()
        self._sources: Optional[tuple] = None  # storage, index, source_manager
        self._stale = False
        self._update_task: Optional[asyncio.Task] = None

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled", False))

    @property
    def model_name(self) -> str:
        return self.config.get("model_name", DEFAULT_MODEL_NAME)

    @property
    def min_score(self) -> float:
        return float(self.config.get("min_score", 0.20))

    @property
    def top_k(self) -> int:
        return int(self.config.get("top_k", 30))

    def load_settings(self) -> dict[str, Any]:
        """Load configuration from .settings/search_config.json."""
        if self.settings_file.exists():
            try:
                with open(self.settings_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.config = {**DEFAULT_CONFIG, **data.get("embedding_search", {})}
            except Exception as e:
                logger.error("Failed to load search_config.json: %s", e)
                self.config = dict(DEFAULT_CONFIG)
        else:
            self.config = dict(DEFAULT_CONFIG)
        return self.config

    def save_settings(self, enabled: bool) -> dict[str, Any]:
        """Save configuration to .settings/search_config.json."""
        self.config["enabled"] = enabled
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            payload = {"embedding_search": self.config}
            with open(self.settings_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except Exception as e:
            logger.error("Failed to save search_config.json: %s", e)
            raise
        return self.config

    def get_status(self) -> dict[str, Any]:
        """Return status information for UI/API consumption."""
        article_ids = {c.article_id for c in self._chunks} if self._chunks else set()
        return {
            "enabled": self.enabled,
            "status": self.status,
            "article_count": len(article_ids),
            "chunk_count": len(self._chunks),
            "last_indexed": self.last_indexed_at,
            "last_error": self.last_error,
            "model_name": self.model_name,
        }

    def _get_model(self):
        """Lazily load the Model2Vec static model."""
        if self._model is None:
            logger.info("Loading Model2Vec model '%s'...", self.model_name)
            from model2vec import StaticModel
            self._model = StaticModel.from_pretrained(self.model_name)
            logger.info("Model2Vec model loaded.")
        return self._model

    def load_cache(self) -> bool:
        """Attempt to load pre-computed embeddings and chunks from disk cache."""
        matrix_path = self.cache_dir / "embeddings.npy"
        chunks_path = self.cache_dir / "chunks.json"
        meta_path = self.cache_dir / "meta.json"

        if self.cache_dir.exists():
            try:
                t0 = time.perf_counter()
                with self._locks.lock_embeddings():
                    # Written last, so without it the other files may not belong together.
                    if not meta_path.exists():
                        return False
                    with open(meta_path, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                    if meta.get("model_name") != self.model_name:
                        logger.info("Embedding cache was built with another model. Will re-index.")
                        return False
                    self._matrix = np.load(matrix_path)
                    with open(chunks_path, "r", encoding="utf-8") as f:
                        self._chunks = [EmbeddingChunk.from_dict(c) for c in json.load(f)]
                if len(self._chunks) != len(self._matrix):
                    raise ValueError("chunks and vectors do not match")
                self.last_indexed_at = meta.get("indexed_at")

                self.status = "ready"
                logger.info(
                    "Loaded cached embeddings in %.3fs (%d chunks, matrix %s)",
                    time.perf_counter() - t0,
                    len(self._chunks),
                    self._matrix.shape,
                )
                return True
            except Exception as e:
                logger.warning("Failed to load embedding cache: %s. Will re-index.", e)
                self._matrix = None
                self._chunks = []
                self.status = "idle"
                return False
        return False

    async def initialize(self, storage, index, source_manager) -> None:
        """Initialize the service on application startup and follow changes of the index."""
        self._sources = (storage, index, source_manager)
        if self.request_update not in index.change_listeners:
            index.change_listeners.append(self.request_update)
        self.load_settings()
        await asyncio.to_thread(self.load_cache)
        if self.enabled:
            self.catch_up()

    def reload_settings(self) -> None:
        """Follow a change of the settings that another process may have made."""
        was_enabled = self.enabled
        self.load_settings()
        if self.enabled and not was_enabled:
            self.catch_up()

    def catch_up(self) -> None:
        """Index in the background what changed while the service was off or disabled."""
        if self.status == "ready":
            self.request_update()
        else:
            asyncio.create_task(self.start_background_indexing(*self._sources))

    async def _collect_articles(self, storage, index, source_manager) -> list[dict[str, Any]]:
        """Collect reachable wiki content: native articles and virtual plugin articles."""
        collected: list[dict[str, Any]] = []
        for meta, content in await collect_article_texts(storage, index, source_manager):
            collected.append({
                "id": meta.id,
                "title": meta.title or meta.id,
                "type": meta.type.value if hasattr(meta.type, "value") else str(meta.type),
                "tags": list(meta.tags or []),
                "categories": list(meta.categories or []),
                "content": content,
            })

        return collected

    def _chunk_article(self, article: dict[str, Any]) -> list[EmbeddingChunk]:
        """Chunk a single article into semantic segments for embedding."""
        chunks: list[EmbeddingChunk] = []
        article_id = article["id"]
        title = article["title"]
        atype = article["type"]
        tags = article["tags"]
        content = article.get("content", "")

        # 1. Summary chunk (Title, tags, categories, ID)
        header_text = f"Title: {title}. Tags: {', '.join(tags)}. ID: {article_id}."
        chunks.append(EmbeddingChunk(
            article_id=article_id,
            title=title,
            article_type=atype,
            tags=tags,
            heading="Overview",
            text=header_text,
        ))

        if not content:
            return chunks

        # Remove HTML comments like <!-- human:start -->
        clean_content = re.sub(r"<!--[\s\S]*?-->", "", content).strip()
        if not clean_content:
            return chunks

        # Split into sections by markdown headings
        # Regex captures heading lines like # Heading or ## Section
        sections = re.split(r"(?m)^(?=#{1,4}\s+)", clean_content)

        for section in sections:
            section = section.strip()
            if not section:
                continue

            lines = section.split("\n", 1)
            heading = ""
            body = section
            if lines[0].startswith("#"):
                heading = lines[0].lstrip("#").strip()
                body = lines[1].strip() if len(lines) > 1 else ""

            # If section body is short, keep as single chunk
            if len(body) <= 600:
                chunk_text = f"{title} - {heading}: {body}" if heading else f"{title}: {body}"
                chunks.append(EmbeddingChunk(
                    article_id=article_id,
                    title=title,
                    article_type=atype,
                    tags=tags,
                    heading=heading or "Content",
                    text=chunk_text.strip(),
                ))
            else:
                # Split large section into paragraphs
                paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
                current_p = ""
                for p in paragraphs:
                    if len(current_p) + len(p) < 600:
                        current_p = f"{current_p}\n\n{p}".strip()
                    else:
                        if current_p:
                            chunk_text = f"{title} - {heading}: {current_p}" if heading else f"{title}: {current_p}"
                            chunks.append(EmbeddingChunk(
                                article_id=article_id,
                                title=title,
                                article_type=atype,
                                tags=tags,
                                heading=heading or "Content",
                                text=chunk_text.strip(),
                            ))
                        current_p = p
                if current_p:
                    chunk_text = f"{title} - {heading}: {current_p}" if heading else f"{title}: {current_p}"
                    chunks.append(EmbeddingChunk(
                        article_id=article_id,
                        title=title,
                        article_type=atype,
                        tags=tags,
                        heading=heading or "Content",
                        text=chunk_text.strip(),
                    ))

        return chunks

    def _process_and_save_index(
        self, articles_data: list[dict[str, Any]], reuse: bool
    ) -> Optional[tuple[list[EmbeddingChunk], np.ndarray, str]]:
        """CPU-heavy processing: chunking, embedding generation, disk saving (runs in worker thread).

        With `reuse`, chunks whose text is already indexed keep their vector.
        Returns the chunks, their vectors and the time, or None if nothing changed.
        """
        t0 = time.perf_counter()
        all_chunks: list[EmbeddingChunk] = []

        for article in articles_data:
            chunks = self._chunk_article(article)
            all_chunks.extend(chunks)

        known: dict[str, np.ndarray] = {}
        if reuse and self._matrix is not None:
            if [c.to_dict() for c in all_chunks] == [c.to_dict() for c in self._chunks]:
                return None
            known = {c.text: row for c, row in zip(self._chunks, self._matrix)}

        new_texts = list(dict.fromkeys(c.text for c in all_chunks if c.text not in known))
        if new_texts:
            logger.info(
                "Computing Model2Vec embeddings for %d of %d chunks across %d articles...",
                len(new_texts), len(all_chunks), len(articles_data),
            )
            raw_embeddings = self._get_model().encode(new_texts)

            # Normalize rows to unit length for fast dot-product cosine similarity
            norms = np.linalg.norm(raw_embeddings, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            known.update(zip(new_texts, (raw_embeddings / norms).astype(np.float32)))

        if all_chunks:
            normalized_matrix = np.stack([known[c.text] for c in all_chunks])
        else:
            normalized_matrix = np.zeros((0, 0), dtype=np.float32)

        meta = {
            "model_name": self.model_name,
            "indexed_at": datetime.now(timezone.utc).isoformat(),
            "article_count": len(articles_data),
            "chunk_count": len(all_chunks),
        }
        try:
            with self._locks.lock_embeddings():
                self._save_cache(all_chunks, normalized_matrix, meta)
        except (LockError, PermissionError) as e:
            # The index in memory is fine, and the next update saves it again.
            logger.warning("Embedding cache not saved: %s", e)

        elapsed = time.perf_counter() - t0
        logger.info(
            "Embedding indexing complete in %.3fs (%d chunks, matrix shape: %s)",
            elapsed, len(all_chunks), normalized_matrix.shape,
        )
        return all_chunks, normalized_matrix, meta["indexed_at"]

    def _save_cache(self, chunks: list[EmbeddingChunk], matrix: np.ndarray, meta: dict[str, Any]) -> None:
        """Write the cache files. The caller holds the lock."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        meta_path = self.cache_dir / "meta.json"
        # Without meta.json an interrupted save is not loaded.
        meta_path.unlink(missing_ok=True)
        np.save(self.cache_dir / "embeddings.npy", matrix)
        with open(self.cache_dir / "chunks.json", "w", encoding="utf-8") as f:
            json.dump([c.to_dict() for c in chunks], f)
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)

    async def _build_index(self, storage, index, source_manager, reuse: bool) -> None:
        """Index all reachable wiki content. The caller holds the lock."""
        articles_data = await self._collect_articles(storage, index, source_manager)
        # Offload CPU chunking and embedding inference to a worker thread
        result = await asyncio.to_thread(self._process_and_save_index, articles_data, reuse)
        if result:
            # Assigned together on the event loop, so a search never sees half of it.
            self._chunks, self._matrix, self.last_indexed_at = result

    def request_update(self) -> None:
        """Bring the index up to date in the background, soon after an edit."""
        if not self.enabled or self.status not in ("ready", "indexing"):
            return
        self._stale = True
        if self._update_task is None or self._update_task.done():
            self._update_task = asyncio.create_task(self._update_while_stale())

    async def _update_while_stale(self) -> None:
        while self._stale:
            await asyncio.sleep(UPDATE_DELAY)
            async with self._indexing_lock:
                self._stale = False
                if not self.enabled or self.status != "ready":
                    return
                try:
                    await self._build_index(*self._sources, reuse=True)
                    self.last_error = None
                except Exception as e:
                    # The previous index stays in use, and the next edit tries again.
                    self.last_error = str(e)
                    logger.error("Embedding index update failed: %s", e, exc_info=True)

    async def start_background_indexing(self, storage, index, source_manager) -> None:
        """Run non-blocking background indexing task."""
        if self.status == "indexing":
            logger.info("Embedding indexing already running. Skipping duplicate call.")
            return

        self.status = "indexing"
        async with self._indexing_lock:
            self.last_error = None
            try:
                await self._build_index(storage, index, source_manager, reuse=False)
                self.status = "ready"
            except Exception as e:
                self.status = "error"
                self.last_error = str(e)
                logger.error("Embedding indexing failed: %s", e, exc_info=True)

    def search(self, query: str, top_k: Optional[int] = None) -> list[dict[str, Any]]:
        """Perform semantic search using cosine similarity over pre-computed vectors."""
        if not self.enabled or self._matrix is None or not self._chunks:
            return []

        q = query.strip()
        if not q:
            return []

        limit = top_k or self.top_k

        try:
            model = self._get_model()
            q_emb = model.encode([q])
            q_norm = np.linalg.norm(q_emb)
            if q_norm > 0:
                q_emb = (q_emb / q_norm).astype(np.float32)

            # Cosine similarity dot product
            scores = np.dot(self._matrix, q_emb.T).flatten()

            # Aggregate best score per article_id
            article_matches: dict[str, dict[str, Any]] = {}
            for idx, score in enumerate(scores):
                if score < self.min_score:
                    continue
                chunk = self._chunks[idx]
                aid = chunk.article_id
                if aid not in article_matches or score > article_matches[aid]["score"]:
                    article_matches[aid] = {
                        "id": aid,
                        "title": chunk.title,
                        "type": chunk.article_type,
                        "tags": chunk.tags,
                        "score": round(float(score), 4),
                        "heading": chunk.heading,
                        "snippet": chunk.text[:220].replace("\n", " ").strip(),
                    }

            ranked = sorted(article_matches.values(), key=lambda x: x["score"], reverse=True)
            return ranked[:limit]
        except Exception as e:
            logger.error("Error during embedding search: %s", e)
            return []
