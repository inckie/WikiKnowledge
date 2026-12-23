"""Text form of articles and resource metadata, shared by all storage backends."""

from __future__ import annotations

import mimetypes
from datetime import datetime, timezone

import frontmatter
import yaml

from wikiknowledge.storage.models import Article, ArticleMeta, ArticleType, ResourceMeta


def parse_article(text: str, default_id: str, default_modified: datetime) -> Article:
    """Parse markdown with YAML frontmatter.

    `default_modified` must stay the same until the article is saved again,
    because clients use the time to detect that an article has changed.
    """
    post = frontmatter.loads(text)

    meta = ArticleMeta(
        id=post.get("id", default_id),
        title=post.get("title", default_id),
        type=ArticleType(post.get("type", "leaf")),
        tags=post.get("tags", []),
        categories=post.get("categories", []),
        created=post.get("created", datetime.now(timezone.utc)),
        modified=post.get("modified", default_modified),
    )

    return Article(meta=meta, content=post.content)


def serialize_article(article: Article) -> str:
    """Return the article as markdown with YAML frontmatter."""
    post = frontmatter.Post(
        content=article.content,
        **{
            "id": article.meta.id,
            "title": article.meta.title,
            "type": article.meta.type.value,
            "tags": article.meta.tags,
            "categories": article.meta.categories,
            "created": article.meta.created.isoformat(),
            "modified": article.meta.modified.isoformat(),
        },
    )
    return frontmatter.dumps(post)


def parse_resource_meta(text: str, meta_filename: str) -> ResourceMeta:
    """Parse the YAML of a .meta sidecar file."""
    data = yaml.safe_load(text)

    # e.g. "logo.svg.meta" → "logo.svg"
    filename = meta_filename.removesuffix(".meta")

    return ResourceMeta(
        id=data.get("id", filename),
        title=data.get("title", filename),
        filename=data.get("filename", filename),
        mime_type=data.get("mime_type", mimetypes.guess_type(filename)[0] or "application/octet-stream"),
        tags=data.get("tags", []),
        categories=data.get("categories", []),
        related=data.get("related", []),
        description=data.get("description", ""),
        created=data.get("created", datetime.now(timezone.utc)),
        modified=data.get("modified", datetime.now(timezone.utc)),
    )


def serialize_resource_meta(meta: ResourceMeta) -> str:
    """Return resource metadata as YAML for a .meta sidecar file."""
    data = {
        "id": meta.id,
        "title": meta.title,
        "filename": meta.filename,
        "mime_type": meta.mime_type,
        "tags": meta.tags,
        "categories": meta.categories,
        "related": meta.related,
        "description": meta.description,
        "created": meta.created.isoformat(),
        "modified": meta.modified.isoformat(),
    }
    return yaml.dump(data, default_flow_style=False, allow_unicode=True)
