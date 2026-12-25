"""WikiPlan Plugin

:wk-id: wikiplan-plugin-source
:wk-tags: knowledge-sources, wikiplan, planning, plugin
:wk-categories: knowledge-sources

Makes the items of a [WikiPlan](https://github.com/inckie/WikiPlan) plan linkable from articles. How to use it is described in [[wikiplan-plugin]].

The plugin reads the files of the plan (`plan.yaml`, `items/*.md` and `media/*`) and never writes them. It does not need WikiPlan to be installed or running.

## Plan Items Are Not Knowledge

A knowledge base describes what is true now, and a plan what should change. If plan items were ordinary virtual articles, agents would find plans when they search for facts. The [[src:wikiknowledge/in-memory-index|in-memory index]] therefore keeps metas with the source type `plan` apart. They can be opened and linked, and they show up as backlinks. They are not in search, article lists, tags, categories or the graph.

## Staying Current

Plans change more often than code. `changed` compares the size and modification time of the plan files with the last scan, and `SourceManager.refresh_plans` scans again when they differ. It runs whenever a plan item or a list of backlinks is read, so no rescan is needed.

Attachments are looked up when an item is rendered, so they need no scan.

An item file that cannot be read, for example because of a merge conflict, is skipped with a warning.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import frontmatter
import yaml

from wikiknowledge.core.parser import extract_wiki_links
from wikiknowledge.core.plugins.base import KnowledgeSourcePlugin
from wikiknowledge.storage.models import ArticleMeta, SourceType, WikiLink

logger = logging.getLogger(__name__)

AI_BLOCK_RE = re.compile(r"^<!-- ai:start -->\n(.*?)\n?^<!-- ai:end -->\s*\Z", re.DOTALL | re.MULTILINE)
# Fenced or inline code (group 1), or a [[link]] outside of it
CODE_OR_LINK_RE = re.compile(
    r"(^(?P<fence>`{3,}|~{3,}).*?^(?P=fence)|(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`))"
    r"|\[\[(?P<target>[^\[\]|\n]+)(?:\|(?P<label>[^\[\]\n]+))?\]\]",
    re.DOTALL | re.MULTILINE,
)
FINISHED = ("done", "cancelled")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif", ".bmp"}


def _label(value: str) -> str:
    """'in_progress' -> 'In progress'"""
    return value.replace("_", " ").capitalize()


class WikiPlanPlugin(KnowledgeSourcePlugin):
    """Exposes plan items as `src:<source>/<item ID>`, for example `src:plan/WP-12`."""

    def __init__(self, source_name: str, kb_name: str = "default"):
        self.source_name = source_name
        self.kb_name = kb_name
        self.config: dict = {}
        self.root_path: Path = Path(".")
        self.prefix = ""
        self.plan_name = ""
        self._items: dict[str, dict] = {}  # item ID -> fields of the file, `description` and `summary`
        self._metas: dict[str, ArticleMeta] = {}
        self._links: dict[str, list[WikiLink]] = {}
        self._scanned: dict[str, tuple[int, int]] | None = None

    async def initialize(self, config: dict) -> None:
        self.config = config
        self._scanned = None
        if config.get("path"):
            self.root_path = Path(config["path"]).resolve()

    def is_available(self) -> bool:
        return bool(self.config.get("path")) and (self.root_path / "plan.yaml").is_file()

    # --- Reading the plan ---

    def _file_states(self) -> dict[str, tuple[int, int]]:
        """Size and modification time of every file of the plan."""
        states = {}
        for directory, pattern in ((self.root_path, "plan.yaml"), (self.root_path / "items", ".md")):
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if entry.name.endswith(pattern):
                            stat = entry.stat()
                            states[entry.name] = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                pass  # a plan without items, or a file that was just removed
        return states

    def changed(self) -> bool:
        """Whether the files differ from the last scan."""
        return self._file_states() != self._scanned

    def _discover_articles_sync(self) -> list[ArticleMeta]:
        self._scanned = self._file_states()  # first, so that a change during the scan leads to another one
        try:
            settings = yaml.safe_load((self.root_path / "plan.yaml").read_text(encoding="utf-8")) or {}
            self.prefix = str(settings["prefix"]).upper()
            self.plan_name = str(settings.get("name") or self.source_name)
        except (OSError, yaml.YAMLError, KeyError, TypeError, AttributeError) as e:
            logger.warning("[wikiplan:%s] Cannot read plan.yaml: %s", self.source_name, e)
            return list(self._metas.values())

        items: dict[str, dict] = {}
        for path in sorted((self.root_path / "items").glob(f"{self.prefix}-*.md")):
            try:
                items[path.stem.upper()] = self._read_item(path)
            except Exception as e:
                logger.warning("[wikiplan:%s] Skipped %s: %s", self.source_name, path.name, e)

        self._items = items
        self._metas = {self._article_id(ref): self._meta(ref, item) for ref, item in items.items()}
        self._links = {
            self._article_id(ref): extract_wiki_links(self._article_id(ref), self._own_text(item))
            for ref, item in items.items()
        }
        logger.info("[wikiplan:%s] Read %d plan items from %s", self.source_name, len(items), self.root_path)
        return list(self._metas.values())

    @staticmethod
    def _read_item(path: Path) -> dict:
        post = frontmatter.loads(path.read_text(encoding="utf-8"))
        item = dict(post.metadata)
        if not item.get("title") or not item.get("kind"):
            raise ValueError("not a plan item")
        summary = AI_BLOCK_RE.search(post.content)
        item["summary"] = summary.group(1).strip() if summary else ""
        item["description"] = AI_BLOCK_RE.sub("", post.content).strip()
        item["modified"] = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        return item

    def _meta(self, ref: str, item: dict) -> ArticleMeta:
        modified = item["modified"]
        try:
            created = datetime.fromisoformat(str(item.get("created_at")))
        except ValueError:
            created = modified
        return ArticleMeta(
            id=self._article_id(ref),
            title=f"{ref} {item['title']}",
            source_type=SourceType.PLAN,
            status=str(item.get("status") or "open"),
            created=created,
            modified=modified,
        )

    # --- Articles ---

    def _article_id(self, ref: str) -> str:
        return f"src:{self.source_name}/{ref}"

    async def get_article_content(self, article_id: str) -> str:
        ref = article_id.partition("/")[2]
        if ref not in self._items:
            raise KeyError(f"Plan item '{ref}' not found in source '{self.source_name}'")
        return self._render(ref)

    async def get_links(self) -> dict[str, list[WikiLink]]:
        return self._links

    def _link(self, ref: str, label: str | None = None) -> str:
        """A wiki link to an item of this plan, or its plain ID if the item is gone."""
        ref = str(ref).upper()
        if ref not in self._items:
            return label or ref
        text = label or f"{ref} {self._items[ref]['title']}"
        return f"[[{self._article_id(ref)}|{re.sub(r'[\[\]|]', ' ', text).strip()}]]"

    def resolve_asset(self, name: str) -> Path | None:
        """The path of an attachment, or None if the plan has no such file."""
        path = self.root_path / "media" / name
        if Path(name).name != name or "\\" in name or name.endswith(".meta") or path.is_symlink() or not path.is_file():
            return None
        return path

    def _file_title(self, name: str) -> str:
        """The title in the `.meta` file of an attachment, or else its name."""
        try:
            meta = yaml.safe_load((self.root_path / "media" / f"{name}.meta").read_text(encoding="utf-8"))
            return str(meta.get("title") or name)
        except (OSError, ValueError, yaml.YAMLError, AttributeError):
            return name

    def _file(self, name: str, label: str | None = None, embed: bool = False) -> str:
        """Markdown that links an attachment, or shows it if it is a picture and `embed` is set."""
        name = name.strip()
        text = re.sub(r"[\[\]|]", " ", label or self._file_title(name)).strip()
        if self.resolve_asset(name) is None:
            return f"{text} (missing file)"
        picture = "!" if embed and Path(name).suffix.lower() in IMAGE_SUFFIXES else ""
        return f"{picture}[{text}](/api/sources/{quote(self.source_name)}/assets/{quote(name)})"

    def _convert_links(self, text: str) -> str:
        """Point [[WP-12]] to the virtual article of that item, and [[file:name]] to the attachment.

        Other links already are article IDs.
        """
        def convert(match: re.Match) -> str:
            target = (match["target"] or "").strip()
            if not match[1] and target.lower().startswith("file:"):
                return self._file(target[5:], match["label"], embed=True)
            target = target.upper()
            if match[1] or not re.fullmatch(rf"{re.escape(self.prefix)}-\d+", target):
                return match[0]
            return self._link(target, match["label"])

        return CODE_OR_LINK_RE.sub(convert, text)

    def _own_text(self, item: dict) -> str:
        """What was written into the item, without the generated lists of related items."""
        texts = (item["description"], item.get("acceptance"), item["summary"])
        return "\n\n".join(self._convert_links(str(text)) for text in texts if text)

    def _render(self, ref: str) -> str:
        item = self._items[ref]
        status = str(item.get("status") or "open")
        facts = [f"**{_label(item['kind'])}**", _label(status)]
        if item.get("priority") and item["priority"] != "normal":
            facts.append(f"{_label(item['priority'])} priority")
        if item.get("deadline"):
            facts.append(f"due {item['deadline']}")
        if item.get("parent"):
            facts.append(f"part of {self._link(item['parent'])}")
        parts = [f"# {ref} {item['title']}", " · ".join(facts)]
        if status not in FINISHED:
            parts.append("> This is planned work. It does not describe how things are now.")

        human = [self._convert_links(item["description"])] if item["description"] else []
        if item.get("acceptance"):
            human += ["## Done when", self._convert_links(str(item["acceptance"]))]
        if human:
            parts += ["<!-- human:start -->", *human, "<!-- human:end -->"]
        if item["summary"]:
            parts += ["<!-- ai:start -->", self._convert_links(item["summary"]), "<!-- ai:end -->"]

        def by_position(ref: str) -> tuple:
            return self._items[ref].get("position") or 0, int(ref.rpartition("-")[2])

        children = sorted((r for r, i in self._items.items() if i.get("parent") == ref), key=by_position)
        # Entries are IDs, or mappings with the ID under `item` when they have further fields.
        relations = {
            "Contains": children,
            "Waits for": self._refs(item.get("depends_on")),
            "Concerns": self._refs(item.get("links")),
        }
        for title, refs in relations.items():
            if refs:
                parts.append(f"## {title}")
                parts.append("\n".join(
                    f"- {self._link(r)}" + (f" ({_label(self._items[r].get('status') or 'open').lower()})" if r in self._items else "")
                    for r in refs
                ))

        if item.get("attachments"):
            parts += ["## Attachments", "\n".join(f"- {self._file(str(name))}" for name in item["attachments"])]

        source = f"📋 **Plan item**: {ref} in {self.plan_name}"
        if self.config.get("url"):
            source += f" ([open in WikiPlan]({self.config['url'].rstrip('/')}/#/item/{ref}))"
        return "\n\n".join([*parts, "---", source]) + "\n"

    @staticmethod
    def _refs(entries) -> list[str]:
        refs = [e.get("item") if isinstance(e, dict) else e for e in entries or []]
        return [str(r).upper() for r in refs if r]
