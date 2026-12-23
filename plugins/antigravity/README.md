# WikiKnowledge Antigravity Plugin

This plugin exposes WikiKnowledge to Antigravity as a single direct-on-disk, multi-KB stdio MCP server (`wikiknowledge.tools.mcp_stdio`) — no HTTP server or pre-registered port required.

## What's included

- `plugin.json` — Antigravity plugin manifest
- `mcp_config.json` — runs `uv run --directory ${WIKIKNOWLEDGE_DIR} python -m wikiknowledge.tools.mcp_stdio --client antigravity-plugin` (no hardcoded paths)
- `skills/wikiknowledge/SKILL.md` — workflow guide for discovering, creating, structuring, and locking knowledge bases
- `rules/AGENTS.md` — always-on safety rules (use MCP tools for locks/index consistency, preserve human blocks)

## Installation (Windows)

Copy this folder into Antigravity's plugins directory (Antigravity skips NTFS junctions during discovery):

```powershell
Copy-Item -Recurse -Force `
  "C:\Work\WikiKnowledge\plugins\antigravity" `
  "$env:USERPROFILE\.gemini\config\plugins\wikiknowledge"
```

Because `mcp_config.json` declares a `WIKIKNOWLEDGE_DIR` variable, the plugin starts disabled: open it in Antigravity's **Customizations / Plugins** page, fill in **WikiKnowledge Directory** with your checkout path (e.g., `C:\Work\WikiKnowledge`), and enable it.

## Coexisting with the Web UI

- The on-disk format (`articles/`, `categories/`, `media/`) is identical to the FastAPI web app (`kb_manager.py` / `kbctl`).
- Ad-hoc KBs created with `init_kb` work immediately over stdio; pass `register=True` to also add them to `config.json` with the next free port so they show up in `kb_manager.py`.
- Writes coordinate via atomic lock files under `<kb_dir>/.locks/` (hidden from git by its own `.gitignore`) and bump `.locks/kb.rev`. If a web server is running for the same KB, `use_kb` warns that the UI may need a refresh/rescan to see direct-disk edits.
