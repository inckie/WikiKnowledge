"""
MCP (Model Context Protocol) server for AI tool access to the knowledge base.

MCP server factory. Gives AI agents full CRUD + query access to the knowledge base.
"""

from __future__ import annotations

import base64
import mimetypes
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
import diff_match_patch as dmp_module

from mcp.server.fastmcp import FastMCP

from wikiknowledge.core.article_content import is_virtual, load_for_edit, read_article
from wikiknowledge.core.graph import KnowledgeGraph
from wikiknowledge.core.history import diff_revision, restore_revision
from wikiknowledge.core.locks import KBLockManager, LockError
from wikiknowledge.core.hybrid_search import hybrid_search
from wikiknowledge.core.search_log import record_miss, top_misses
from wikiknowledge.core.index import KnowledgeIndex, rebuild_full_index
from wikiknowledge.storage.base import (
    EditConflictError,
    HistoryNotSupportedError,
    StorageBackend,
    edit_author,
)
from wikiknowledge.storage.models import (
    Article,
    ArticleMeta,
    ArticleType,
    ResourceMeta,
)


class _KnowledgeMCP(FastMCP):
    """FastMCP that records which client makes a change."""

    default_author = "mcp"

    async def call_tool(self, name, arguments):
        try:
            author = self.get_context().session.client_params.clientInfo.name
        except (AttributeError, ValueError):
            author = self.default_author
        token = edit_author.set(author)
        try:
            return await super().call_tool(name, arguments)
        finally:
            edit_author.reset(token)


def create_mcp_server(
    storage: StorageBackend,
    index: KnowledgeIndex,
    graph: KnowledgeGraph,
    source_manager,
    client_name: str = "wikiknowledge",
    embedding_service=None,
) -> FastMCP:
    """Create an MCP server with tools for knowledge base access.

    This server is mounted on the FastAPI app and allows AI agents
    (via IDE integration) to read, write, and query articles.
    With an `embedding_service`, `search` also finds articles by meaning.
    """

    mcp = _KnowledgeMCP(
        "WikiKnowledge",
        instructions=(
            "WikiKnowledge is a hierarchical knowledge graph system built over "
            "markdown files. Articles use YAML frontmatter for metadata and "
            "[[wiki-links]] for internal connections. Category articles use "
            "<!-- human:start/end --> and <!-- ai:start/end --> markers to "
            "separate human-written from AI-generated content. "
            "Use these tools to read, create, update, and query articles."
        ),
    )
    mcp.default_author = client_name

    def _get_kb_dir() -> Path | None:
        # Local folder of the KB; None when no KB is active (and for mocks in tests).
        # Resolved dynamically so proxied/switchable backends return the active KB dir.
        try:
            candidate = getattr(storage, "knowledge_dir", None)
        except RuntimeError:
            return None
        return candidate if isinstance(candidate, Path) else None

    def _get_lock_manager() -> KBLockManager | None:
        current = _get_kb_dir()
        return KBLockManager(current, client=client_name) if current is not None else None

    @mcp.tool()
    async def get_article(article_id: str) -> str:
        """Read a full article (metadata + content) by its ID.

        Returns the article as YAML frontmatter + markdown body.
        """
        try:
            article = await read_article(article_id, storage, index, source_manager)
        except KeyError as e:
            return f"Error: Article '{article_id}' not found. {e}"

        meta = article.meta
        body_content = article.content
        if "![" in body_content:
            from wikiknowledge.core.transclusion import resolve_transclusions
            body_content = await resolve_transclusions(
                content=body_content,
                current_article_id=article_id,
                storage=storage,
                source_manager=source_manager,
                index=index,
                format="markdown",
            )

        return (
            f"---\n"
            f"id: {meta.id}\n"
            f"title: {meta.title}\n"
            f"type: {meta.type.value}\n"
            f"tags: {meta.tags}\n"
            f"categories: {meta.categories}\n"
            f"created: {meta.created.isoformat()}\n"
            f"modified: {meta.modified.isoformat()}\n"
            f"---\n\n"
            f"{body_content}"
        )

    @mcp.tool()
    async def list_articles(
        article_type: str | None = None,
        tag: str | None = None,
        category: str | None = None,
    ) -> str:
        """List articles, optionally filtered by type ('leaf'/'category'), tag, or category ID.

        Returns a formatted list of article IDs and titles. Articles from connected
        sources (src:/gdrive:) are counted in a note but not listed.
        """
        source_metas = [m for aid, m in index._all_meta.items() if is_virtual(aid)]
        if tag:
            metas = await storage.get_by_tag(tag)
            source_metas = [m for m in source_metas if tag in m.tags]
        elif category:
            metas = await storage.get_by_category(category)
            source_metas = [m for m in source_metas if category in m.categories]
        else:
            atype = ArticleType(article_type) if article_type else None
            metas = await storage.list_articles(atype)
            if atype:
                source_metas = [m for m in source_metas if m.type == atype]

        note = (
            f"\n\nNot listed: {len(source_metas)} matching article(s) from connected sources "
            f"(src:/gdrive:). Find them with search or get_category_members."
            if source_metas
            else ""
        )
        if not metas:
            return f"No articles found.{note}"

        lines = [f"Found {len(metas)} article(s):\n"]
        for m in metas:
            lines.append(
                f"- [{m.type.value}] {m.id}: \"{m.title}\" "
                f"tags={m.tags} categories={m.categories}"
            )
        return "\n".join(lines) + note

    @mcp.tool()
    async def save_article(
        article_id: str,
        title: str,
        article_type: str,
        tags: list[str],
        categories: list[str],
        content: str,
        base_modified: str | None = None,
    ) -> str:
        """Create or update an article.

        Args:
            article_id: URL-safe unique identifier (slug).
            title: Human-readable title.
            article_type: 'leaf' or 'category'.
            tags: List of freeform tags.
            categories: List of category article IDs this article belongs to.
            content: Markdown body content (without frontmatter).
            base_modified: When replacing an article, the `modified` value from your
                get_article call. The save is refused if someone changed the article since.

        Returns confirmation with the saved article ID.
        """
        if article_id.startswith("src:"):
            return f"Error: Cannot manually save virtual source articles ({article_id})"

        lock_mgr = _get_lock_manager()
        try:
            with (lock_mgr.lock_article(article_id) if lock_mgr else nullcontext()):
                is_new = not await storage.article_exists(article_id)

                # Preserve original created timestamp if updating
                created = datetime.now(timezone.utc)
                revision = None
                if is_new and base_modified:
                    return f"Error: Article '{article_id}' not found. It was deleted or renamed after you read it."
                if not is_new:
                    try:
                        existing = await load_for_edit(storage, article_id, base_modified)
                        created = existing.meta.created
                        revision = existing.revision
                    except KeyError:
                        pass

                article = Article(
                    meta=ArticleMeta(
                        id=article_id,
                        title=title,
                        type=ArticleType(article_type),
                        tags=tags,
                        categories=categories,
                        created=created,
                        modified=datetime.now(timezone.utc),
                    ),
                    content=content,
                    revision=revision,
                )

                meta = await storage.save_article(article)
                index.rebuild_article(article_id, meta, content)
                if lock_mgr:
                    lock_mgr.bump_revision()
        except (LockError, EditConflictError) as e:
            return f"Error: {e}"

        action = "Created" if is_new else "Updated"
        return f"{action} article '{article_id}' ({title})"

    @mcp.tool()
    async def update_article(
        article_id: str,
        title: str | None = None,
        article_type: str | None = None,
        tags: list[str] | None = None,
        categories: list[str] | None = None,
        content: str | None = None,
        content_patches: str | None = None,
        base_modified: str | None = None,
    ) -> str:
        """Update an existing article using partial metadata, full content replacement, or diff-match-patch patches.

        Args:
            article_id: URL-safe unique identifier of existing article.
            title: Human-readable title (optional).
            article_type: 'leaf' or 'category' (optional).
            tags: List of freeform tags (optional).
            categories: List of category article IDs (optional).
            content: Entire new Markdown body content (optional).
            content_patches: Patches in standard diff-match-patch text format (optional).
            base_modified: The `modified` value from your get_article call (optional). The
                update is refused if someone changed the article since. Always pass it with
                `content`, because that replaces the whole body.

        Returns confirmation of the update.
        """
        if is_virtual(article_id):
            if content is not None or content_patches is not None or title is not None or article_type is not None:
                return f"Error: Cannot update content, title, or type of virtual article '{article_id}'"
            
            if not article_id.startswith("gdrive:"):
                return f"Error: Metadata updates are only supported for Google Drive articles."

            # Check if there is a plugin with the article, preferring bidirectional
            found_plugin = source_manager.get_google_drive_plugin(article_id, require_bidirectional=True)
            
            if not found_plugin:
                # Provide a more helpful error if the article exists but isn't bidirectional
                if source_manager.get_google_drive_plugin(article_id, require_bidirectional=False):
                    return f"Error: Source for '{article_id}' is not configured as bidirectional."
                return f"Error: Google Drive article '{article_id}' not found in any available source."

            try:
                # Need to get current tags/cats if they are not provided
                current_meta = index.get_meta(article_id)
                if not current_meta:
                    return f"Error: Article '{article_id}' not found in index."
                    
                new_tags = tags if tags is not None else current_meta.tags
                new_cats = categories if categories is not None else current_meta.categories
                
                found_plugin.update_article_metadata(article_id, new_tags, new_cats)
                
                # Update in-memory index immediately
                updated_meta = ArticleMeta(
                    id=current_meta.id,
                    title=current_meta.title,
                    type=current_meta.type,
                    source_type=current_meta.source_type,
                    tags=new_tags,
                    categories=new_cats,
                    created=current_meta.created,
                    modified=current_meta.modified,
                )
                index._all_meta[article_id] = updated_meta
                index.notify_changed()
                return f"Updated metadata for Google Drive article '{article_id}'"
            except Exception as e:
                return f"Error updating metadata: {e}"

        lock_mgr = _get_lock_manager()
        try:
            with (lock_mgr.lock_article(article_id) if lock_mgr else nullcontext()):
                try:
                    existing = await load_for_edit(storage, article_id, base_modified)
                except KeyError:
                    return f"Error: Article '{article_id}' not found"

                if title is not None:
                    existing.meta.title = title
                if article_type is not None:
                    existing.meta.type = ArticleType(article_type)
                if tags is not None:
                    existing.meta.tags = tags
                if categories is not None:
                    existing.meta.categories = categories

                if content is not None:
                    existing.content = content
                elif content_patches is not None:
                    dmp = dmp_module.diff_match_patch()
                    try:
                        patches = dmp.patch_fromText(content_patches)
                        new_text, results = dmp.patch_apply(patches, existing.content)
                        if not all(results):
                            return "Error: Some patches could not be applied cleanly."
                        existing.content = new_text
                    except Exception as e:
                        return f"Error: Failed to apply patches: {e}"

                meta = await storage.save_article(existing)
                index.rebuild_article(article_id, meta, existing.content)
                if lock_mgr:
                    lock_mgr.bump_revision()
        except (LockError, EditConflictError) as e:
            return f"Error: {e}"

        return f"Updated article '{article_id}'"

    @mcp.tool()
    async def delete_article(article_id: str) -> str:
        """Delete an article by its ID."""
        lock_mgr = _get_lock_manager()
        try:
            with (lock_mgr.lock_article(article_id) if lock_mgr else nullcontext()):
                await storage.delete_article(article_id)
                index.remove_article(article_id)
                if lock_mgr:
                    lock_mgr.bump_revision()
            return f"Deleted article '{article_id}'"
        except (LockError, EditConflictError) as e:
            return f"Error: {e}"
        except KeyError:
            return f"Error: Article '{article_id}' not found"

    @mcp.tool()
    async def move_article(
        article_id: str,
        new_id: str,
        title: str | None = None,
        article_type: str | None = None,
        tags: list[str] | None = None,
        categories: list[str] | None = None,
        content: str | None = None,
        content_patches: str | None = None,
        update_links: bool = True,
        base_modified: str | None = None,
    ) -> str:
        """Rename an article and optionally update all references to it globally.
        
        Args:
            article_id: The current ID of the article.
            new_id: The new ID to assign to the article.
            title: Optional new title.
            article_type: Optional new type (leaf, category).
            tags: Optional new list of tags.
            categories: Optional new list of categories.
            content: Optional new content (full replacement).
            content_patches: Optional patches string in diff-match-patch format.
            update_links: Whether to update all wiki links and category references globally.
            base_modified: The `modified` value from your get_article call (optional). The
                move is refused if someone changed the article since.
        """
        from wikiknowledge.core.refactor import rename_article
        lock_mgr = _get_lock_manager()
        try:
            updates = {
                "title": title,
                "type": article_type,
                "tags": tags,
                "categories": categories,
                "content": content,
                "content_patches": content_patches,
            }
            updates = {k: v for k, v in updates.items() if v is not None}
            with (lock_mgr.lock_kb() if lock_mgr else nullcontext()):
                await rename_article(storage, index, article_id, new_id, updates, update_links, base_modified)
                if lock_mgr:
                    lock_mgr.bump_revision()
            return f"Moved article '{article_id}' to '{new_id}'"
        except (LockError, EditConflictError) as e:
            return f"Error: {e}"
        except KeyError:
            return f"Error: Article '{article_id}' not found"
        except ValueError as e:
            return f"Error: {e}"

    @mcp.tool()
    async def move_resource(
        resource_id: str,
        new_id: str,
        update_references: bool = True
    ) -> str:
        """Rename a resource and optionally update all references to it globally.
        
        Args:
            resource_id: The current ID of the resource.
            new_id: The new ID to assign to the resource.
            update_references: Whether to update all file links globally.
        """
        from wikiknowledge.core.refactor import rename_resource
        lock_mgr = _get_lock_manager()
        try:
            with (lock_mgr.lock_kb() if lock_mgr else nullcontext()):
                await rename_resource(storage, index, resource_id, new_id, update_references)
                if lock_mgr:
                    lock_mgr.bump_revision()
            return f"Moved resource '{resource_id}' to '{new_id}'"
        except (LockError, EditConflictError) as e:
            return f"Error: {e}"
        except KeyError:
            return f"Error: Resource '{resource_id}' not found"
        except (ValueError, FileExistsError) as e:
            return f"Error: {e}"

    try:
        offer_history = storage.has_history
    except RuntimeError:
        # No KB is active yet, and the one opened later may have history.
        offer_history = True
    if offer_history:
        _add_history_tools(mcp, storage, index, _get_lock_manager)

    @mcp.tool()
    async def get_backlinks(article_id: str) -> str:
        """Get all articles that link to a given article ('What links here').

        Returns a list of source articles with their titles. If a WikiPlan plan is
        connected, the plan items that mention the article follow: what is going to
        change here. Read one with get_article.
        """
        await source_manager.refresh_plans(index)
        backlinks = index.what_links_here(article_id)
        planned = index.planned_here(article_id)
        if not backlinks and not planned:
            return f"No articles link to '{article_id}'."

        lines = [f"Articles linking to '{article_id}':\n"] if backlinks else [f"No articles link to '{article_id}'."]
        for bl in backlinks:
            source_meta = index.get_meta(bl.source_id)
            title = source_meta.title if source_meta else "Unknown"
            display = f" (as '{bl.display_text}')" if bl.display_text else ""
            lines.append(f"- {bl.source_id}: \"{title}\" at line {bl.line_number}{display}")
        if planned:
            lines.append("\nPlan items that mention it:\n")
            lines += [f"- {m.id}: \"{m.title}\" ({m.status})" for m in planned]
        return "\n".join(lines)

    @mcp.tool()
    async def get_category_members(category_id: str) -> str:
        """Get all articles belonging to a specific category.

        Returns article IDs and titles of all members.
        """
        member_ids = index.articles_in_category(category_id)
        if not member_ids:
            return f"No articles in category '{category_id}'."

        lines = [f"Articles in category '{category_id}':\n"]
        for mid in sorted(member_ids):
            meta = index.get_meta(mid)
            if meta:
                lines.append(f"- [{meta.type.value}] {mid}: \"{meta.title}\"")
        return "\n".join(lines)

    @mcp.tool()
    async def get_category_status(category_id: str) -> str:
        """Check if a category article's summary is outdated ('dirty').

        A category is dirty if any of its member articles have been modified
        more recently than the category article itself, OR if its AI summary
        block is missing any of its member articles.

        Returns the dirty status, reasons if dirty, and the category's modification time.
        """
        # Get category article metadata
        category_meta = index.get_meta(category_id)
        if not category_meta:
            return f"Error: Category '{category_id}' not found."
        if category_meta.type != ArticleType.CATEGORY:
            return f"Error: Article '{category_id}' is not a category."

        # Get members
        member_ids = index.articles_in_category(category_id)
        if not member_ids:
            return (
                f"Category '{category_id}' is not dirty (it has no members).\n"
                f"- Category modified: {category_meta.modified.isoformat()}"
            )

        # Get category article content
        try:
            category_article = await storage.get_article(category_id)
            content = category_article.content
        except Exception as e:
            return f"Error reading category '{category_id}': {e}"

        # 1. Timestamp comparison
        member_metas = [index.get_meta(mid) for mid in member_ids]
        member_metas = [m for m in member_metas if m is not None]
        if not member_metas:
            return (
                f"Category '{category_id}' is not dirty (it has no valid members).\n"
                f"- Category modified: {category_meta.modified.isoformat()}"
            )
        most_recent_member = max(member_metas, key=lambda m: m.modified)
        is_dirty_by_timestamp = most_recent_member.modified > category_meta.modified

        # 2. Content inclusion comparison
        ai_start = content.rfind("<!-- ai:start -->")
        ai_end = content.rfind("<!-- ai:end -->")
        
        ai_block = ""
        if ai_start != -1 and ai_end != -1 and ai_end > ai_start:
            ai_block = content[ai_start:ai_end]
            
        missing_members = []
        for mid in sorted(member_ids):
            if f"[[{mid}]]" not in ai_block and f"[[{mid}|" not in ai_block:
                missing_members.append(mid)
                
        is_dirty_by_content = len(missing_members) > 0

        is_dirty = is_dirty_by_timestamp or is_dirty_by_content

        if is_dirty:
            reasons = []
            if is_dirty_by_timestamp:
                reasons.append(
                    f"- Most recent member ('{most_recent_member.id}') modified later: {most_recent_member.modified.isoformat()}"
                )
            if is_dirty_by_content:
                missing_str = "\n  ".join([f"- {mid}" for mid in missing_members])
                reasons.append(f"- Missing members in AI summary:\n  {missing_str}")
                
            reasons_str = "\n".join(reasons)
            return (
                f"Category '{category_id}' is dirty.\n"
                f"Reasons:\n{reasons_str}\n"
                f"- Category modified: {category_meta.modified.isoformat()}"
            )
        else:
            return (
                f"Category '{category_id}' is not dirty (all members present and timestamps valid).\n"
                f"- Category modified: {category_meta.modified.isoformat()}"
            )

    @mcp.tool()
    async def search(query: str) -> str:
        """Ranked search across article titles, ids, tags and bodies,
        including connected sources (src:/gdrive:).

        Every word must match (any order); if nothing matches all words, the
        articles matching the most words are returned, marked as partial.
        Code identifiers and error strings work as queries.
        Returns the best 25 article IDs with titles and a matching line.

        If semantic search is enabled for the knowledge base, up to 10 articles
        that are close in meaning but do not contain the words are listed after
        that, so a question in plain language works too.
        """
        results, partial = await hybrid_search(query, storage, index, source_manager, embedding_service)
        by_word = [r for r in results if r.match_type != "semantic"]
        by_meaning = [r for r in results if r.match_type == "semantic"][:10]
        # Words nobody used yet are worth reporting even if something similar exists.
        record_miss(_get_kb_dir(), query, len(by_word), partial)
        if not results:
            return f"No results for '{query}'."

        def describe(found):
            for r in found:
                yield f"- [{r.meta.type.value}] {r.meta.id}: \"{r.meta.title}\""
                if r.snippet:
                    yield f"    > {r.snippet}"

        lines = []
        if by_word:
            by_word = by_word[:25]
            kind = "partial matches (no article has every word)" if partial else "matches"
            lines += [f"Search results for '{query}' — top {len(by_word)} {kind}:\n", *describe(by_word)]
        else:
            lines.append(f"No article contains the words of '{query}'.")
        if by_meaning:
            lines += ["\nSimilar in meaning, without the words:\n", *describe(by_meaning)]
        return "\n".join(lines)

    @mcp.tool()
    async def kb_health(max_kb: int = 15) -> str:
        """Maintenance report: what to fix or write next in this knowledge base.

        Lists files that failed to load (bad frontmatter or .meta YAML), broken
        wiki-links, native articles nothing links to, leaf articles
        larger than `max_kb` kilobytes, and the searches that most often found
        nothing or only partial matches (a recurring miss is a missing article).
        """
        out = []

        load_errors = storage.load_errors
        out.append(f"## Files that failed to load ({len(load_errors)})")
        out += [f"- {name}: {err}" for name, err in sorted(load_errors.items())]
        if load_errors:
            out.append("  (each is missing from the index, so every link to it shows up as broken below)")

        broken = index.get_broken_links()
        out.append("")
        out.append(f"## Broken links ({len(broken)})")
        out += [f"- {l.source_id} → [[{l.target_id}]]" + (f" (line {l.line_number})" if l.line_number else "")
                for l in sorted(broken, key=lambda l: (l.source_id, l.target_id))]

        await source_manager.refresh_plans(index)
        known = index._all_meta.keys() | index._all_resource_meta.keys() | index.plan_items.keys()
        planned = sorted({(item, l.target_id) for item, links in index.plan_links.items() for l in links
                          if index.plan_items[item].status not in ("done", "cancelled")
                          and l.target_id.split("#")[0].strip() not in known})
        if planned:
            out.append(f"\n## Articles that only the plan mentions ({len(planned)})")
            out += [f"- {item} → [[{target}]]" for item, target in planned]
            out.append("  (still to be written, or renamed: then correct the link in the plan)")

        def is_root(meta):  # a top-level category: nothing above it to link it
            return meta.type == ArticleType.CATEGORY and not meta.categories

        orphans = sorted(aid for aid, meta in index._all_meta.items()
                         if not is_root(meta) and not is_virtual(aid) and not index.back_links.get(aid))
        out.append(f"\n## Not linked from anywhere ({len(orphans)})")
        out += [f"- {aid}: \"{index._all_meta[aid].title}\"" for aid in orphans]

        sizes = await storage.get_leaf_sizes()
        big = sorted(((size, aid) for aid, size in sizes.items() if size > max_kb * 1024), reverse=True)
        out.append(f"\n## Leaves over {max_kb} KB ({len(big)})")
        out += [f"- {aid}: {size / 1024:.1f} KB" for size, aid in big]

        current_kb_dir = _get_kb_dir()
        misses = top_misses(current_kb_dir)
        out.append(f"\n## Frequent search misses ({len(misses)})")
        out += [f"- \"{q}\": missed {n}×" + (f", {empty}× with no result at all" if empty else ", partial matches only")
                for q, n, empty in misses]
        return "\n".join(out)

    @mcp.tool()
    async def get_all_tags() -> str:
        """List all tags used across the knowledge base with their usage counts."""
        tag_counts = await storage.get_all_tags()
        if not tag_counts:
            return "No tags found."

        lines = ["Tags:\n"]
        for tag, count in tag_counts.items():
            lines.append(f"- {tag}: {count} article(s)")
        return "\n".join(lines)

    @mcp.tool()
    async def rebuild_index() -> str:
        """Rebuild the knowledge index from the storage backend and plugins.

        This reads all articles and resources from disk and plugins, re-parses their
        frontmatter and links, and reconstructs the in-memory indices
        (tags, categories, backlinks, resource graph edges).
        """
        await storage.initialize()
        
        from wikiknowledge.core.index import rebuild_full_index
        await rebuild_full_index(index, storage, source_manager)
        
        return "Knowledge index rebuilt successfully."

    # --- Resource tools ---

    @mcp.tool()
    async def get_resource(resource_id: str) -> str:
        """Read resource metadata by its ID.

        Returns resource metadata as YAML. For text-based resources
        (like SVG), also includes the file content. For binary files,
        includes the base64-encoded content.
        """
        try:
            resource = await storage.get_resource(resource_id)
        except KeyError:
            return f"Error: Resource '{resource_id}' not found"

        meta = resource.meta
        result = (
            f"id: {meta.id}\n"
            f"title: {meta.title}\n"
            f"filename: {meta.filename}\n"
            f"mime_type: {meta.mime_type}\n"
            f"tags: {meta.tags}\n"
            f"categories: {meta.categories}\n"
            f"related: {meta.related}\n"
            f"description: {meta.description}\n"
            f"created: {meta.created.isoformat()}\n"
            f"modified: {meta.modified.isoformat()}\n"
        )

        # Include content for resources
        if resource.data:
            text_prefixes = (
                "text/",
                "message/",
                "image/svg",
                "application/json",
                "application/javascript",
                "application/xml",
                "application/yaml",
                "application/x-yaml",
                "application/x-sh",
                "application/x-python",
                "application/sql",
                "application/graphql",
                "application/toml",
                "application/x-toml",
                "application/x-httpd-php",
                "application/x-ruby",
                "application/x-perl",
                "application/x-tex",
                "application/x-latex",
                "application/ld+json",
            )
            if meta.mime_type.startswith(text_prefixes):
                try:
                    text_content = resource.data.decode("utf-8")
                    result += f"\n--- content ---\n{text_content}"
                except UnicodeDecodeError:
                    b64_content = base64.b64encode(resource.data).decode("utf-8")
                    result += f"\n--- base64 content ---\n{b64_content}"
            else:
                b64_content = base64.b64encode(resource.data).decode("utf-8")
                result += f"\n--- base64 content ---\n{b64_content}"
        else:
            result += "\n(Empty file)"

        return result

    @mcp.tool()
    async def list_resources() -> str:
        """List all media resources in the knowledge base.

        Returns a formatted list of resource IDs, titles, and MIME types.
        """
        metas = await storage.list_resources()
        if not metas:
            return "No resources found."

        lines = [f"Found {len(metas)} resource(s):\n"]
        for m in metas:
            lines.append(
                f"- {m.id}: \"{m.title}\" ({m.mime_type}) "
                f"tags={m.tags} related={m.related}"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def upload_resource(
        resource_id: str,
        title: str,
        data: str,
        is_base64: bool = False,
        mime_type: Optional[str] = None,
        tags: Optional[list[str]] = None,
        categories: Optional[list[str]] = None,
        related: Optional[list[str]] = None,
        description: Optional[str] = None,
    ) -> str:
        """Upload or update a media resource in the knowledge base.

        Args:
            resource_id: Unique ID including file extension (e.g., 'logo.svg').
            title: Human-readable title of the resource.
            data: Raw string content (for text/SVG) or base64-encoded binary string.
            is_base64: Set to True if `data` is a base64-encoded string.
            mime_type: Optional MIME type (e.g., 'image/svg+xml'). Guessed from extension if omitted.
            tags: List of tags.
            categories: List of categories.
            related: List of related article IDs (outgoing links).
            description: Summary/description of the resource content for non-multimodal LLMs.
        """
        if is_base64:
            try:
                raw_data = base64.b64decode(data)
            except Exception as e:
                return f"Error: Invalid base64 data: {e}"
        else:
            raw_data = data.encode("utf-8")

        if not mime_type:
            mime_type = mimetypes.guess_type(resource_id)[0] or "application/octet-stream"

        now = datetime.now(timezone.utc)
        created = now
        try:
            existing_meta = await storage.get_resource_meta(resource_id)
            created = existing_meta.created
        except KeyError:
            pass

        meta = ResourceMeta(
            id=resource_id,
            title=title,
            filename=resource_id,
            mime_type=mime_type,
            tags=tags or [],
            categories=categories or [],
            related=related or [],
            description=description or "",
            created=created,
            modified=now,
        )

        try:
            saved_meta = await storage.save_resource(resource_id, raw_data, meta)
            index.rebuild_resource(resource_id, saved_meta)
            return (
                f"Success: Resource '{resource_id}' uploaded successfully.\n"
                f"Embed syntax: [[file:{resource_id}|{title}]]"
            )
        except Exception as e:
            return f"Error: Failed to save resource '{resource_id}': {e}"

    @mcp.tool()
    async def replace_resource(
        resource_id: str,
        data: str,
        is_base64: bool = False,
        mime_type: Optional[str] = None,
        title: Optional[str] = None,
        tags: Optional[list[str]] = None,
        categories: Optional[list[str]] = None,
        related: Optional[list[str]] = None,
        description: Optional[str] = None,
    ) -> str:
        """Replace the file content of an existing media resource, optionally updating its metadata.
        
        Args:
            resource_id: Unique ID of the resource to replace (e.g., 'logo.svg').
            data: Raw string content (for text/SVG) or base64-encoded binary string.
            is_base64: Set to True if `data` is a base64-encoded string.
            mime_type: Optional MIME type (e.g., 'image/svg+xml'). Guessed from resource_id if omitted.
            title: Optional updated title (preserves existing title if omitted).
            tags: Optional updated tags list (preserves existing tags if omitted).
            categories: Optional updated categories list (preserves existing categories if omitted).
            related: Optional updated related article IDs (preserves existing related if omitted).
            description: Optional updated summary/description (preserves existing description if omitted).
        """
        try:
            resource = await storage.get_resource(resource_id)
        except KeyError:
            return f"Error: Resource '{resource_id}' not found."

        if is_base64:
            try:
                raw_data = base64.b64decode(data)
            except Exception as e:
                return f"Error: Invalid base64 data: {e}"
        else:
            raw_data = data.encode("utf-8")

        meta = resource.meta

        if title is not None:
            meta.title = title
        if tags is not None:
            meta.tags = tags
        if categories is not None:
            meta.categories = categories
        if related is not None:
            meta.related = related
        if description is not None:
            meta.description = description

        if mime_type is not None:
            meta.mime_type = mime_type
        elif not meta.mime_type or meta.mime_type == "application/octet-stream":
            meta.mime_type = mimetypes.guess_type(resource_id)[0] or "application/octet-stream"

        meta.modified = datetime.now(timezone.utc)

        try:
            saved_meta = await storage.save_resource(resource_id, raw_data, meta)
            index.rebuild_resource(resource_id, saved_meta)
            return f"Success: Resource '{resource_id}' replaced successfully."
        except Exception as e:
            return f"Error: Failed to replace resource '{resource_id}': {e}"

    @mcp.tool()
    async def update_resource(
        resource_id: str,
        title: Optional[str] = None,
        data: Optional[str] = None,
        is_base64: bool = False,
        mime_type: Optional[str] = None,
        tags: Optional[list[str]] = None,
        categories: Optional[list[str]] = None,
        related: Optional[list[str]] = None,
        description: Optional[str] = None,
    ) -> str:
        """Update metadata and/or replace file content for an existing media resource.
        
        Args:
            resource_id: Unique ID of the resource to update.
            title: Human-readable title (optional).
            data: Raw string content or base64-encoded binary string to replace file data (optional).
            is_base64: Set to True if `data` is a base64-encoded string.
            mime_type: Optional MIME type (e.g., 'image/svg+xml').
            tags: List of tags (optional).
            categories: List of categories (optional).
            related: List of related article IDs (optional).
            description: Summary/description of the resource (optional).
        """
        try:
            resource = await storage.get_resource(resource_id)
        except KeyError:
            return f"Error: Resource '{resource_id}' not found."
            
        meta = resource.meta
        
        if title is not None:
            meta.title = title
        if tags is not None:
            meta.tags = tags
        if categories is not None:
            meta.categories = categories
        if related is not None:
            meta.related = related
        if description is not None:
            meta.description = description

        raw_data = resource.data
        if data is not None:
            if is_base64:
                try:
                    raw_data = base64.b64decode(data)
                except Exception as e:
                    return f"Error: Invalid base64 data: {e}"
            else:
                raw_data = data.encode("utf-8")

            if mime_type is not None:
                meta.mime_type = mime_type
            elif not meta.mime_type or meta.mime_type == "application/octet-stream":
                meta.mime_type = mimetypes.guess_type(resource_id)[0] or "application/octet-stream"
        elif mime_type is not None:
            meta.mime_type = mime_type
            
        meta.modified = datetime.now(timezone.utc)
        
        try:
            saved_meta = await storage.save_resource(resource_id, raw_data, meta)
            index.rebuild_resource(resource_id, saved_meta)
            return f"Success: Resource '{resource_id}' updated successfully."
        except Exception as e:
            return f"Error: Failed to update resource '{resource_id}': {e}"

    @mcp.tool()
    async def delete_resource(resource_id: str) -> str:
        """Delete a media resource and its metadata sidecar from the knowledge base.

        Args:
            resource_id: Unique ID of the resource to delete.
        """
        try:
            await storage.delete_resource(resource_id)
            index.remove_resource(resource_id)
            return f"Success: Resource '{resource_id}' deleted successfully."
        except KeyError:
            return f"Error: Resource '{resource_id}' not found."
        except Exception as e:
            return f"Error: Failed to delete resource '{resource_id}': {e}"

    @mcp.tool()
    async def list_sources() -> list[dict]:
        """List all configured knowledge sources and their connection status."""
        return source_manager.get_status()

    @mcp.tool()
    async def rescan_sources() -> str:
        """Re-initialize all sources and rebuild the knowledge graph index."""
        try:
            await source_manager.initialize()

            # Sync Google Drive sources (fetches new/changed docs)
            sync_results = await source_manager.sync_all()

            virtual_count = await rebuild_full_index(index, storage, source_manager)
            synced = ", ".join(f"{s}: {r}" for s, r in sync_results.items()) if sync_results else "none"
            return (
                f"Successfully rebuilt index and rescanned sources. "
                f"Discovered {virtual_count} virtual articles. "
                f"Drive sync results: {synced}"
            )
        except Exception as e:
            return f"Error triggering rescan: {e}"

    return mcp


def _add_history_tools(mcp: FastMCP, storage: StorageBackend, index: KnowledgeIndex, get_lock_manager) -> None:
    """Add the tools for storage backends that keep history."""

    @mcp.tool()
    async def get_article_history(article_id: str, limit: int = 20) -> str:
        """List the revisions of an article with author and time, latest first.

        Args:
            article_id: ID of an existing article. History from before a rename is included.
            limit: Maximum number of revisions to list.
        """
        try:
            revisions = await storage.get_article_history(article_id)
        except HistoryNotSupportedError as e:
            return f"Error: {e}"
        except KeyError:
            return f"Error: Article '{article_id}' not found"

        lines = [f"{len(revisions)} revision(s) of '{article_id}', latest first:\n"]
        for r in revisions[:limit]:
            note = f" as '{r.article_id}'" if r.article_id != article_id else ""
            lines.append(f"- {r.revision}: {r.operation}{note} by {r.author}, {r.saved.isoformat()}")
        if len(revisions) > limit:
            lines.append(f"({len(revisions) - limit} older not shown)")
        return "\n".join(lines)

    @mcp.tool()
    async def get_article_revision(article_id: str, revision: int, diff: str | None = None) -> str:
        """Read an old revision of an article, or see what changed.

        Args:
            article_id: ID of an existing article.
            revision: Revision number from get_article_history.
            diff: Omit it to get the full article. 'previous' returns what this revision
                changed, 'current' returns what has changed since it, both as a unified diff.
        """
        if diff not in (None, "previous", "current"):
            return "Error: diff must be 'previous' or 'current'"
        try:
            if diff:
                return await diff_revision(storage, article_id, revision, diff) or "No changes."
            article = await storage.get_article_revision(article_id, revision)
        except (HistoryNotSupportedError, ValueError) as e:
            return f"Error: {e}"
        except KeyError as e:
            return f"Error: {e.args[0]}"
        meta = article.meta
        return (
            f"---\nid: {meta.id}\ntitle: {meta.title}\ntype: {meta.type.value}\n"
            f"tags: {meta.tags}\ncategories: {meta.categories}\nrevision: {revision}\n---\n\n"
            f"{article.content}"
        )

    @mcp.tool()
    async def list_deleted_articles() -> str:
        """List deleted articles that restore_article can bring back, latest first."""
        try:
            deleted = await storage.list_deleted_articles()
        except HistoryNotSupportedError as e:
            return f"Error: {e}"
        if not deleted:
            return "No deleted articles."
        return "\n".join(
            f"- {d.id}: \"{d.title}\" deleted by {d.author}, {d.deleted.isoformat()}" for d in deleted
        )

    @mcp.tool()
    async def restore_article(
        article_id: str, revision: int | None = None, base_modified: str | None = None
    ) -> str:
        """Return an article to an old revision, or bring back a deleted article.

        The restored version is saved as a new revision, so nothing is lost.

        Args:
            article_id: ID of the article.
            revision: Revision number from get_article_history. Omit it to bring back the
                most recently deleted article with this ID.
            base_modified: The `modified` value from your get_article call (optional). The
                restore is refused if someone changed the article since.
        """
        lock_mgr = get_lock_manager()
        try:
            with (lock_mgr.lock_article(article_id) if lock_mgr else nullcontext()):
                if revision is not None:
                    await restore_revision(storage, index, article_id, revision, base_modified)
                    done = f"Restored '{article_id}' to revision {revision}"
                else:
                    deleted = await storage.list_deleted_articles()
                    key = next((d.key for d in deleted if d.id == article_id), None)
                    if key is None:
                        return f"Error: No deleted article '{article_id}'"
                    article = await storage.undelete_article(key)
                    index.rebuild_article(article_id, article.meta, article.content)
                    done = f"Brought back deleted article '{article_id}'"
                if lock_mgr:
                    lock_mgr.bump_revision()
            return done
        except (LockError, EditConflictError, HistoryNotSupportedError, ValueError) as e:
            return f"Error: {e}"
        except KeyError as e:
            return f"Error: {e.args[0]}"
