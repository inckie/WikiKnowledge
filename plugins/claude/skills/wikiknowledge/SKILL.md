---
name: wikiknowledge
description: Create, browse, search, and maintain hierarchical WikiKnowledge markdown knowledge bases directly on disk via the wikiknowledge MCP server, while staying compatible with the web UI and parallel lock files. Use when the user asks about, searches, writes, or creates a WikiKnowledge knowledge base, or works in a directory containing articles/, categories/, and media/.
---

# WikiKnowledge

Use the `wikiknowledge` MCP tools to work with local WikiKnowledge knowledge bases directly on disk — no HTTP server or pre-registered port required.

## 1. Selecting or creating a knowledge base

- **Discover existing KBs:** call `list_kbs` to see every KB in `config.json`, whether its directory exists, whether its web server is currently running, and which KB is active.
- **Open a KB:** call `use_kb(kb)` with either a configured name (e.g., `"self"`, `"Applicaster"`) or a filesystem path (e.g., `"C:/path/to/repo/.agents/knowledge"`). If the web server for that KB is running, `use_kb` prints a warning so you know the UI may need a refresh/rescan after direct-disk edits.
- **Find the current project's KB:** relative paths resolve against the WikiKnowledge checkout, not your working directory, so always pass absolute paths. The current project is `${CLAUDE_PROJECT_DIR}`; its KB, if it has one, is usually in `.agents/knowledge` or `knowledge` under it.
- **Create a new KB on the fly:** call `init_kb(path, name=None, title=None, register=False, backend=None)`. This creates `articles/`, `categories/`, `media/`, and `.locks/`, seeds `categories/overview.md`, and activates the new KB immediately.
  - Set `register=True` only when the user wants the new KB added to `config.json` with the next free port so it appears in `kb_manager.py` and `kbctl` for web UI browsing.
  - Set `backend="sqlite"` only when the user asks for a SQLite KB: a stand-alone one that several agents edit, kept in one `kb.sqlite` file with revision history. KBs that belong to a code project stay markdown.

## 2. Navigating and structuring knowledge

- **Start from category overviews:** call `get_article("overview")` or `list_articles(article_type="category")` before diving into individual leaves. WikiKnowledge is organized as a hierarchical, summary-driven graph.
- **Search before creating:** call `search(query)` to avoid duplicate articles. Search misses are logged and surfaced by `kb_health`.
- **Knowledge and plans:** a KB says what is true now. If a WikiPlan plan is connected (type `WikiPlanPlugin` in `list_sources`), `get_backlinks` also lists the plan items that mention an article, and `get_article("src:plan/WP-12")` reads one. Plan items do not appear in `search`. Do not write plans into articles: link to the item instead.
- **Two article types:**
  - `leaf`: focused topic note stored under `articles/<id>.md`.
  - `category`: superstructure/overview article stored under `categories/<id>.md`.
- **Frontmatter & links:**
  - Articles use URL-safe slug IDs (`id`), `title`, `type` (`leaf` or `category`), `tags`, `categories`, `created`, and `modified`.
  - Connect articles with `[[article-id]]` or `[[article-id|Display Text]]`.
  - When you replace the `content` of an existing article, pass the `modified` value from your `get_article` call as `base_modified`. If the save is refused, read the article again and redo the edit on the latest version.
  - In a SQLite KB, `get_article_history` and `get_article_revision` show who changed what, and `restore_article` undoes a bad edit or a deletion. Markdown KBs have their history in git.
  - Use `move_article` / `move_resource` when renaming so references and backlinks are updated globally.
- **Human vs. AI markers in category articles:**
  - Never overwrite or remove content inside `<!-- human:start -->` ... `<!-- human:end -->`.
  - Put generated/maintained summaries inside `<!-- ai:start -->` ... `<!-- ai:end -->`.
  - Call `get_category_status(category_id)` to check whether a category summary is outdated or missing members.

## 3. Parallel access and lock files

- All mutating MCP tools acquire filesystem locks under `<kb_dir>/.locks/` (per-article locks for `save_article`/`update_article`/`delete_article`, and a KB-wide `_kb.lock` for `move_article`/`move_resource`) and bump `.locks/kb.rev`.
- If a tool returns a lock error (e.g., `'<id>' is locked by ... (pid ...) since ...`), do **not** bypass it by editing the markdown file directly. Call `kb_locks` to inspect active locks, inform the user, or retry once the lock clears.
- Stale locks (dead PID or expired TTL) are swept automatically.
