---
categories:
- system-architecture
- user-manual
created: '2026-12-22T11:56:58.502637+00:00'
id: antigravity-plugin
modified: '2026-12-23T00:39:04.565595+00:00'
tags:
- plugin
- antigravity
- mcp
- stdio
- locks
- multi-kb
title: Antigravity Plugin & Direct-Disk Multi-KB Stdio MCP
type: leaf
---

# Antigravity Plugin & Direct-Disk Multi-KB Stdio MCP

The Antigravity plugin gives AI agents direct-on-disk access to local WikiKnowledge knowledge bases over stdio MCP — with no HTTP server, no pre-assigned ports, and the ability to create new knowledge bases on the fly while staying fully compatible with the web UI.

---

## 1. Direct-Disk Stdio vs. `kb-mcp` (HTTP/SSE Relay)

WikiKnowledge supports two stdio MCP entrypoints:

| Aspect | [[src:wikiknowledge/kb-mcp\|kb-mcp]] (HTTP/SSE Relay) | `wikiknowledge.tools.mcp_stdio` (Direct-Disk Plugin) |
| --- | --- | --- |
| **Transport** | Spawns/ensures FastAPI server via [[src:wikiknowledge/kbctl\|kbctl]] and relays stdio to `/mcp/sse/` | Runs `FastMCP` directly over stdio against the local filesystem |
| **Ports / Processes** | One uvicorn process and port per KB | Single Python process; lazily loads KBs into memory on demand |
| **Shared State** | Single in-memory index shared with the web UI | Separate in-memory index; coordinated via `.locks/` and `kb.rev` |
| **Semantic Search** | If enabled for the KB | If enabled for the KB; each process loads the model on first use |
| **Unregistered KBs** | Requires an entry in `config.json` | Can open any KB path on disk or create new KBs with `init_kb` |

Use `kb-mcp` when multiple HTTP/UI clients are actively editing the same running server instance. Use the direct-disk plugin for zero-setup, port-free agent access and ad-hoc knowledge base creation.

---

## 2. Repository Layout (`plugins/antigravity/`)

Distributable harness plugins live under top-level `plugins/` (separate from `.agents/`, which holds repo-local customizations and design docs) so each harness has its own folder. The Claude Code counterpart, `plugins/claude/`, is described in [[claude-plugin|Claude Code Plugin]]:

```text
plugins/antigravity/
├── plugin.json                         # Antigravity manifest (name, logo, suggestedPrompts)
├── mcp_config.json                     # Stdio MCP config using ${WIKIKNOWLEDGE_DIR}
├── README.md                           # Install & setup notes
├── assets/logo.svg                     # Plugin icon
├── rules/AGENTS.md                     # Always-on lock & human-block safety rules
└── skills/wikiknowledge/SKILL.md       # Authoring & multi-KB workflow skill
```

---

## 3. Configuration & Installation

`plugins/antigravity/mcp_config.json` avoids hardcoded absolute paths by using a plugin variable (`WIKIKNOWLEDGE_DIR`) and `uv run --directory`:

```json
{
  "mcpServers": {
    "wikiknowledge": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "${WIKIKNOWLEDGE_DIR}",
        "python",
        "-m",
        "wikiknowledge.tools.mcp_stdio",
        "--client",
        "antigravity-plugin"
      ],
      "env": {
        "PYTHONPATH": "${WIKIKNOWLEDGE_DIR}"
      },
      "variables": [
        {
          "name": "WIKIKNOWLEDGE_DIR",
          "title": "WikiKnowledge Directory",
          "description": "Path to your local WikiKnowledge checkout (e.g., C:\\Work\\WikiKnowledge)"
        }
      ]
    }
  }
}
```

- `--directory` runs inside the checkout using the project's `.venv` Python (no global Python required).
- `PYTHONPATH=${WIKIKNOWLEDGE_DIR}` keeps `wikiknowledge` importable even without an editable package install.

### Installing on Windows

Copy `plugins/antigravity/` to `%USERPROFILE%\.gemini\config\plugins\wikiknowledge` as a real directory copy — **do not use an NTFS junction**, because Antigravity skips junctions during plugin discovery:

```powershell
Copy-Item -Recurse -Force `
  "C:\Work\WikiKnowledge\plugins\antigravity" `
  "$env:USERPROFILE\.gemini\config\plugins\wikiknowledge"
```

Because `mcp_config.json` declares `variables`, the plugin starts disabled until you open it in **Customizations / Plugins**, set **WikiKnowledge Directory**, and enable it.

---

## 4. Multi-KB Lifecycle Tools

`wikiknowledge.tools.mcp_stdio` wraps the [[src:wikiknowledge/storage-abstraction|storage backend]], `KnowledgeIndex`, `KnowledgeGraph`, and `SourceManager` behind dynamic proxies so all existing CRUD, search, resource, and health tools operate on whichever KB is active. It adds four lifecycle tools:

- `list_kbs()` — lists KBs from `config.json` (plus any active unregistered KB), showing directory existence, port, web server status, and which KB is active.
- `use_kb(kb)` — opens and activates a KB by configured name (e.g., `"FluentOS"`) **or** direct filesystem path (e.g., `"C:\\Work\\AICreature\\knowledge"`). A path that is registered in `config.json` opens under its configured name. Reports how many articles are native and how many come from connected sources, and warns if a web server for that KB is currently running.
- `init_kb(path, name=None, title=None, register=False, backend=None)` — creates `articles/`, `categories/`, `media/`, and `.locks/`, seeds `categories/overview.md` with [[human-protected-blocks|human/AI markers]], and activates the new KB immediately. Passing `register=True` also adds it to `config.json` with the next free port so it appears in [[src:wikiknowledge/kb-manager|kb_manager.py]] and [[src:wikiknowledge/kbctl|kbctl]]. With `backend="sqlite"` it creates a [[src:wikiknowledge/sqlite-storage|SQLite knowledge base]] instead of the folders.
- `kb_locks()` — sweeps stale locks and reports active lock files in the current KB.

---

## 5. Parallel Access & Atomic Lock Files

To coordinate concurrent processes (for example, the Antigravity plugin and the FastAPI web server) without a central daemon, `wikiknowledge/core/locks.py` (`KBLockManager`) stores readable lock files under `<kb_dir>/.locks/`. The folder holds its own `.gitignore`, so it stays out of git in any repository:

- **Per-article lock:** `.locks/articles/<safe_id>.lock` (used by `save_article`, `update_article`, and `delete_article`).
- **KB-wide lock:** `.locks/_kb.lock` (used by `move_article` and `move_resource`, blocking article locks held by other PIDs).
- **Embedding cache lock:** `.locks/_embeddings.lock` (held while the shared cache of [[embedding-search|embedding search]] is read or written; processes wait for it instead of failing).
- **Revision marker:** `.locks/kb.rev`, bumped atomically on every mutation so cached processes know when to reload from disk.

Locks are created atomically with `os.open(..., os.O_CREAT | os.O_EXCL | os.O_WRONLY)` and store JSON metadata (`target`, `pid`, `client`, `acquired_at`, `ttl_seconds`). Dead PIDs (reusing `_pid_alive` from [[src:wikiknowledge/kbctl|kbctl]]) and expired TTL locks are swept automatically. On contention, mutating tools return a clear error naming the holding client and PID rather than clobbering the file.

For broader authoring and setup context, see [[local-setup-and-mcp|Local Setup and MCP Configuration]], [[ai-interaction-guide|AI Interaction Guide]], and [[human-protected-blocks|Human-Protected Blocks]].