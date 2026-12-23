# WikiKnowledge Claude Code Plugin

This plugin exposes WikiKnowledge to Claude Code as a single direct-on-disk, multi-KB stdio MCP server (`wikiknowledge.tools.mcp_stdio`), with no HTTP server or pre-registered port required. It is the Claude Code counterpart of [`plugins/antigravity`](../antigravity/README.md).

## What's included

- `.claude-plugin/plugin.json` - manifest; declares the `wikiknowledge_dir` option that Claude Code asks for
- `.mcp.json` - runs `uv run --directory <wikiknowledge_dir> python -m wikiknowledge.tools.mcp_stdio --client claude-plugin` (no hardcoded paths)
- `skills/wikiknowledge/SKILL.md` - workflow guide for discovering, creating, structuring, and locking knowledge bases, also available as `/wikiknowledge:wikiknowledge`
- `rules/AGENTS.md` - always-on safety rules (use MCP tools for locks/index consistency, preserve human blocks)
- `hooks/hooks.json` - `SessionStart` hook that loads those rules, because Claude Code plugins have no always-on rules folder. Keep `rules/AGENTS.md` ASCII-only so Windows PowerShell 5.1 reads it correctly

The marketplace catalog that makes the plugin installable is `.claude-plugin/marketplace.json` at the repository root.

## Installation

Prerequisites: `uv` on your `PATH` and a local WikiKnowledge checkout. Run `uv sync` in the checkout once first, so the server's first start does not have to download dependencies.

From a shell (PowerShell shown; use your own checkout path):

```powershell
claude plugin marketplace add "C:\Work\WikiKnowledge"
claude plugin install wikiknowledge@wikiknowledge --config "wikiknowledge_dir=C:\Work\WikiKnowledge"
```

Or inside Claude Code, run `/plugin marketplace add C:\Work\WikiKnowledge`, then `/plugin install wikiknowledge@wikiknowledge`, and fill in **WikiKnowledge Directory** when asked.

Start a new session (or run `/reload-plugins`) and check `/mcp` for the `wikiknowledge` server.

A marketplace added from a local path loads the plugin in place, so edits under `plugins/claude/` apply at the next session start. If you add the marketplace from GitHub instead, Claude Code uses a cached copy that only updates when `version` in `plugin.json` changes; you still need the local checkout for the server itself.

## Coexisting with the Web UI

- The on-disk format (`articles/`, `categories/`, `media/`) is identical to the FastAPI web app (`kb_manager.py` / `kbctl`).
- Ad-hoc KBs created with `init_kb` work immediately over stdio; pass `register=True` to also add them to `config.json` with the next free port so they show up in `kb_manager.py`.
- Writes coordinate via atomic lock files under `<kb_dir>/.locks/` and bump `.locks/kb.rev`. This repository ignores `.locks/` in git; add it to `.gitignore` in any other repository that holds a knowledge base. If a web server is running for the same KB, `use_kb` warns that the UI may need a refresh/rescan to see direct-disk edits.
