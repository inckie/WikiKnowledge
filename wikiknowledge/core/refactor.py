"""Refactoring Operations

:wk-id: refactoring
:wk-tags: python, refactor, operations
:wk-categories: system-architecture

Core operations for refactoring/renaming articles and resources across the knowledge base.

Global rename operations with cross-article link updates.
"""

import re

from wikiknowledge.core.article_content import load_for_edit

async def rename_article(storage, index, old_id: str, new_id: str, updates: dict = None, update_links: bool = True, base_modified: str = None):
    """Rename an article and optionally update all references to it."""
    existing = await load_for_edit(storage, old_id, base_modified)
    
    try:
        await storage.get_article(new_id)
        raise ValueError(f"Article '{new_id}' already exists")
    except KeyError:
        pass
        
    existing.meta.id = new_id
    if updates:
        if "title" in updates and updates["title"] is not None:
            existing.meta.title = updates["title"]
        if "type" in updates and updates["type"] is not None:
            from wikiknowledge.storage.models import ArticleType
            existing.meta.type = ArticleType(updates["type"])
        if "tags" in updates and updates["tags"] is not None:
            existing.meta.tags = updates["tags"]
        if "categories" in updates and updates["categories"] is not None:
            existing.meta.categories = updates["categories"]
        if "content" in updates and updates["content"] is not None:
            existing.content = updates["content"]
        elif "content_patches" in updates and updates["content_patches"] is not None:
            import diff_match_patch as dmp_module
            dmp = dmp_module.diff_match_patch()
            patches = dmp.patch_fromText(updates["content_patches"])
            new_text, results = dmp.patch_apply(patches, existing.content)
            if not all(results):
                raise ValueError("Error: Some patches could not be applied cleanly.")
            existing.content = new_text
        
    backlinks = index.what_links_here(old_id) if update_links else []
    affected_article_ids = set(bl.source_id for bl in backlinks if not bl.is_file_link)
    if update_links and existing.meta.type.value == "category":
        affected_article_ids.update(index.articles_in_category(old_id))

    changed_articles = []
    changed_resources = []
    with storage.transaction(f"Rename {old_id} to {new_id}"):
        new_meta = await storage.rename_article(old_id, existing)

        for a_id in affected_article_ids:
            try:
                a = await storage.get_article(a_id)
            except KeyError:
                continue

            changed = False

            if old_id in a.meta.categories:
                a.meta.categories = [new_id if c == old_id else c for c in a.meta.categories]
                changed = True

            pattern = re.compile(r'\[\[' + re.escape(old_id) + r'(\|.*?)?\]\]')
            new_content = pattern.sub(r'[[' + new_id + r'\1]]', a.content)
            if new_content != a.content:
                a.content = new_content
                changed = True

            if changed:
                changed_articles.append((await storage.save_article(a), a.content))

        for bl in backlinks:
            if bl.source_id in index._all_resource_meta:
                r_meta = await _replace_related(storage, bl.source_id, old_id, new_id)
                if r_meta:
                    changed_resources.append(r_meta)

    # The index follows only after everything is saved.
    index._remove_article(old_id)
    index.rebuild_article(new_id, new_meta, existing.content)
    for meta, content in changed_articles:
        index.rebuild_article(meta.id, meta, content)
    for r_meta in changed_resources:
        index.rebuild_resource(r_meta.id, r_meta)

    return new_meta


async def _replace_related(storage, resource_id: str, old_id: str, new_id: str):
    """Update a `related` entry of a resource. Returns its metadata if it changed."""
    try:
        r_meta = await storage.get_resource_meta(resource_id)
    except KeyError:
        return None
    if old_id not in r_meta.related:
        return None
    r_meta.related = [new_id if x == old_id else x for x in r_meta.related]
    return await storage.save_resource_meta(r_meta)


async def rename_resource(storage, index, old_id: str, new_id: str, update_references: bool = True):
    """Rename a resource and optionally update all references to it."""
    try:
        await storage.get_resource_meta(new_id)
        raise ValueError(f"Resource '{new_id}' already exists")
    except KeyError:
        pass
        
    backlinks = index.what_links_here(old_id) if update_references else []
    affected_article_ids = set(bl.source_id for bl in backlinks)

    changed_articles = []
    changed_resources = []
    with storage.transaction(f"Rename resource {old_id} to {new_id}"):
        new_meta = await storage.rename_resource(old_id, new_id)

        for a_id in affected_article_ids:
            if a_id in index._all_meta:
                try:
                    a = await storage.get_article(a_id)
                except KeyError:
                    continue

                pattern = re.compile(r'\[\[file:' + re.escape(old_id) + r'(\|.*?)?\]\]', flags=re.IGNORECASE)
                new_content = pattern.sub(r'[[file:' + new_id + r'\1]]', a.content)

                if new_content != a.content:
                    a.content = new_content
                    changed_articles.append((await storage.save_article(a), a.content))

        for bl in backlinks:
            if bl.source_id in index._all_resource_meta:
                r_meta = await _replace_related(storage, bl.source_id, old_id, new_id)
                if r_meta:
                    changed_resources.append(r_meta)

    # The index follows only after everything is saved.
    index._remove_resource(old_id)
    index.rebuild_resource(new_id, new_meta)
    for meta, content in changed_articles:
        index.rebuild_article(meta.id, meta, content)
    for r_meta in changed_resources:
        index.rebuild_resource(r_meta.id, r_meta)

    return new_meta
