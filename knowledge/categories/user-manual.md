---
categories:
- overview
created: '2026-06-21T10:00:00+00:00'
id: user-manual
modified: '2026-12-23T04:26:01.934311+00:00'
tags:
- user-manual
- guide
- ai
title: User & AI Authoring Manual
type: category
---

<!-- human:start -->
This category contains all the user manuals, styling guidelines, and AI interaction instructions for the WikiKnowledge system.

If you are a human or AI looking to author content, organize data, or configure your settings, this is your entry point. This section is strictly separated from the backend engineering details (which live in [[system-architecture]]).
<!-- human:end -->

<!-- ai:start -->
### [[ai-interaction-guide|AI Interaction Guide for WikiKnowledge]]
The primary manual for AI agents, outlining the strict step-by-step workflow for reading, searching, and correctly formatting markdown data before saving it to the graph.

### [[antigravity-plugin|Antigravity Plugin & Direct-Disk Multi-KB Stdio MCP]]
Setup, usage, and multi-KB lifecycle tools (`list_kbs`, `use_kb`, `init_kb`, `kb_locks`) for connecting Antigravity directly to local knowledge bases on disk with atomic lock-file coordination.

### [[claude-plugin|Claude Code Plugin]]
Installing and configuring the bundled Claude Code plugin, which connects Claude Code to local knowledge bases on disk through the same multi-KB stdio server.

### [[ai-settings-and-mcp-binding|AI Settings and Web UI Configuration]]
Instructions on configuring your AI settings via the Web UI and using the Floating AI Chat Window.

### [[embedding-search|Embedding Search & Hybrid Retrieval]]
User and architectural guide for enabling semantic vector search, understanding hybrid match ranking, and rebuilding vector indices.

### [[ai-source-code-annotations|AI Source Code Annotations Guide]]
A guide on how to embed WikiKnowledge metadata directly into source code repositories so they can be indexed as virtual articles.

### [[knowledge-driven-development|Knowledge-Driven Development]]
Principles for running a software project from its knowledge base: a constitution and laws that keep AI agents focused, top-down waves that carry decisions into code, evidence that design goals still hold, and categories that give each reader their own angle.

### [[markup-conventions|Markup Conventions]]
The foundational rules defining how to write WikiKnowledge markdown, covering frontmatter syntax, wiki links, mermaid diagrams, and human-protected blocks.
<!-- ai:end -->