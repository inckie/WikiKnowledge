---
categories:
- system-architecture
- user-manual
created: '2026-12-23T00:21:07.474712+00:00'
id: claude-plugin
modified: '2026-12-23T00:21:07.474712+00:00'
tags:
- plugin
- claude
- mcp
- stdio
- multi-kb
title: Claude Code Plugin
type: leaf
---

# Claude Code Plugin

The Claude Code plugin in `plugins/claude/` gives Claude Code the same direct-on-disk, multi-KB access as the [[antigravity-plugin|Antigravity plugin]]. Both launch the same server, `wikiknowledge.tools.mcp_stdio`; lifecycle tools, lock files, and the comparison with `kb-mcp` are described there. This article covers only what is specific to Claude Code.

---

## 1. Repository Layout

```text
.claude-plugin/marketplace.json         # Marketplace catalog (repository root), points at ./plugins/claude
plugins/claude/
├── .claude-plugin/plugin.json          # Manifest and the wikiknowledge_dir user option
├── .mcp.json                           # Stdio MCP config using ${user_config.wikiknowledge_dir}
├── README.md                           # Install & setup notes
├── hooks/hooks.json                    # SessionStart hook that loads the rules
├── rules/AGENTS.md                     # Always-on lock & human-block safety rules
└── skills/wikiknowledge/SKILL.md       # Authoring & multi-KB workflow skill
```

---

## 2. Differences from the Antigravity Plugin

| Aspect | Antigravity | Claude Code |
| --- | --- | --- |
| **Checkout path** | `WIKIKNOWLEDGE_DIR` in `mcp_config.json` `variables` | `wikiknowledge_dir` in `plugin.json` `userConfig` |
| **Always-on rules** | `rules/AGENTS.md` is loaded natively | `SessionStart` hook prints `rules/AGENTS.md` into context |
| **Installation** | Copy the folder into the plugins directory | Add the repository as a marketplace, then install |
| **Lock file client name** | `antigravity-plugin` | `claude-plugin` |

- `rules/AGENTS.md` and `SKILL.md` are separate copies in each plugin, because a plugin cannot reference files outside its own directory. Change both when the workflow changes.
- `rules/AGENTS.md` must stay ASCII-only: the hook runs `cat`, which may be Windows PowerShell 5.1, and that misreads UTF-8 without a BOM.
- The server's working directory is the WikiKnowledge checkout, so `use_kb` and `init_kb` need absolute paths. The skill tells Claude the current project's path.

---

## 3. Installation

Run `uv sync` in the checkout once, then:

```powershell
claude plugin marketplace add "C:\Work\WikiKnowledge"
claude plugin install wikiknowledge@wikiknowledge --config "wikiknowledge_dir=C:\Work\WikiKnowledge"
```

Start a new session and check `/mcp` for the `wikiknowledge` server. A marketplace added from a local path loads the plugin in place, so edits apply at the next session start.

After editing the plugin, check it with `claude plugin validate --strict plugins/claude`.

For other clients, see [[local-setup-and-mcp|Local Setup and MCP Configuration]].
