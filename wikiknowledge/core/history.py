"""Comparing and restoring old article revisions, for storage backends with history."""

from __future__ import annotations

import difflib

from wikiknowledge.core.article_content import load_for_edit
from wikiknowledge.storage.models import Article


def _lines(article: Article) -> list[str]:
    """The parts of an article that a person edits, one line each."""
    meta = article.meta
    header = [
        f"id: {meta.id}",
        f"title: {meta.title}",
        f"type: {meta.type.value}",
        f"tags: {', '.join(meta.tags)}",
        f"categories: {', '.join(meta.categories)}",
        "",
    ]
    return header + article.content.splitlines()


def diff_articles(old: Article, new: Article) -> str:
    """Return a unified diff without file names. It is empty if nothing changed."""
    diff = difflib.unified_diff(_lines(old), _lines(new), lineterm="")
    return "\n".join(list(diff)[2:])


async def diff_revision(storage, article_id: str, revision: int, against: str = "previous") -> str:
    """Compare a revision with the one before it, or with the current article.

    With "previous", the diff shows what the revision changed. With "current",
    it shows what has changed since.
    """
    article = await storage.get_article_revision(article_id, revision)
    if against == "current":
        return diff_articles(article, await storage.get_article(article_id))
    if revision == 1:
        return "\n".join(f"+{line}" for line in _lines(article))
    return diff_articles(await storage.get_article_revision(article_id, revision - 1), article)


async def restore_revision(
    storage, index, article_id: str, revision: int, base_modified: str | None = None
) -> Article:
    """Save the title, type, tags, categories and text of an old revision as a new one."""
    article = await load_for_edit(storage, article_id, base_modified)
    old = await storage.get_article_revision(article_id, revision)
    article.meta.title = old.meta.title
    article.meta.type = old.meta.type
    article.meta.tags = old.meta.tags
    article.meta.categories = old.meta.categories
    article.content = old.content
    meta = await storage.save_article(article)
    index.rebuild_article(article_id, meta, article.content)
    return article
