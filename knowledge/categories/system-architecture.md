---
categories:
- overview
created: '2026-06-19T21:00:00+00:00'
id: system-architecture
modified: '2026-12-23T00:39:04.565595+00:00'
tags:
- architecture
- overview
- design
title: System Architecture
type: category
---

<!-- human:start -->
This category outlines the internal implementation and backend engineering architecture of the WikiKnowledge system. 

It covers the technical execution details of the graph database, the API layer, and the extensible plugin system, isolated entirely from user-facing authoring manuals.

## Architecture Overview

```mermaid
flowchart TD
    Client[Browser UI / SPA] --> API[FastAPI Backend]
    API --> Index[In-Memory Index]
    API --> Storage[Storage Backend]
    API --> AIService[AI Service / MCP Server]
    API --> EmbeddingService[Embedding Search Service]
    
    Storage --> FS[(Markdown Files)]
    Storage --> SQLite[(kb.sqlite)]
    EmbeddingService --> VectorCache[(Vector Cache: .index/embeddings/)]
    
    Index -. Builds from .- Storage
    Index -. Builds from .- SourceMgr[Source Manager]
    
    SourceMgr --> Plugins{Plugins}
    Plugins --> SourceCode[Source Code Plugin]
    Plugins --> GDrive[Google Drive Plugin]
    Plugins --> Markdown[Markdown Files Plugin]
```
<!-- human:end -->

<!-- ai:start -->
### [[antigravity-plugin|Antigravity Plugin & Direct-Disk Multi-KB Stdio MCP]]
Direct-on-disk multi-KB stdio MCP server (`wikiknowledge.tools.mcp_stdio`), atomic lock-file coordination under `.locks/` (`wikiknowledge/core/locks.py`), and the bundled `plugins/antigravity/` package for port-free agent access and on-the-fly knowledge base creation.

### [[claude-plugin|Claude Code Plugin]]
The `plugins/claude/` package and repository-root marketplace catalog, and how they differ from the Antigravity plugin (user option for the checkout path, `SessionStart` hook for always-on rules).

### [[embedding-search|Embedding Search & Hybrid Retrieval Architecture]]
Explains the vector search engine built on Model2Vec (`minishlab/potion-base-8M`), non-blocking background indexing, chunking strategy, and the hybrid retrieval ranking algorithm.

### [[src:wikiknowledge/embedding-search-service|Embedding Search Service]]
Provides fast semantic search across WikiKnowledge articles using lightweight static embeddings (Model2Vec), indexing native markdown and virtual plugin articles without blocking the FastAPI event loop.

### [[src:wikiknowledge/ai-service-architecture|AI Service & MCP Architecture]]
Explains the backend implementation of WikiKnowledge's AI integration, detailing how `AIService` manages FastAPI lifecycles and the active Model Context Protocol execution loop.

### [[src:wikiknowledge/fastapi-backend|FastAPI Backend]]
Details the REST API layer that handles requests and serves data to the frontend UI and AI integrations.

### [[src:wikiknowledge/in-memory-index|In-Memory Index]]
Describes the core graph database mechanism that powers WikiKnowledge, allowing fast traversal of wiki links and categories without a traditional SQL database.

### [[src:wikiknowledge/kb-manager|Knowledge Base Manager]]
Explains the lifecycle and configuration of knowledge base instances running inside the backend.

### [[src:wikiknowledge/kbctl|Knowledge Base Control (kbctl)]]
Command-line counterpart to the Tkinter manager for scripts and autonomous agents; manages background instance lifecycles, readiness probes, client leases, and idle reapers.

### [[src:wikiknowledge/kb-mcp|MCP stdio shim (kb-mcp)]]
Presents a knowledge base instance as a standard I/O MCP server to clients by ensuring the instance is running, acquiring leases, and relaying JSON-RPC messages to the SSE transport.

### [[src:wikiknowledge/storage-abstraction|Storage Abstraction Layer]]
Outlines how WikiKnowledge abstracts data storage, allowing swapping between flat markdown files and a SQLite database.

### [[src:wikiknowledge/sqlite-storage|SQLite Storage Backend]]
Keeps a stand-alone knowledge base with the history of every article in one `kb.sqlite` file, for several agents that edit through one server.

### [[src:wikiknowledge/sqlite-revision-store|SQLite Revision Store]]
The versioned file store under the SQLite backend: stable GUIDs, latest text in full, older versions as reverse diff-match-patch deltas.

### [[src:wikiknowledge/git-history-import|Git History Import]]
Packs the git history of a knowledge base into a revision store and verifies it against git.

### [[src:wikiknowledge/search-miss-log|Search Miss Log]]
Records searches that returned no matches or only partial matches so `kb_health` can surface missing articles and knowledge gaps.

### [[local-setup-and-mcp|Local Setup and MCP Configuration]]
The deployment instructions for standing up the backend architecture locally and configuring the Model Context Protocol (including SSE clients and the Antigravity and Claude Code stdio plugins).

### [[knowledge-sources|Knowledge Sources]]
The architecture behind the plugin system that allows external data (like source code or Google Drive) to be indexed natively into the knowledge graph.

### [[src:wikiknowledge/data-models|Data Models]]
Pydantic data model foundation for WikiKnowledge articles, resources, and links.

### [[src:wikiknowledge/markdown-storage|Markdown Storage Backend]]
Implements the StorageBackend contract using the local filesystem, storing articles as Markdown files with YAML frontmatter.

### [[src:wikiknowledge/refactoring|Refactoring Operations]]
Core operations for refactoring and renaming articles and resources across the knowledge base with cross-article link updates.

### [[src:wikiknowledge/transclusion-engine|Transclusion Engine]]
Resolves and renders article and section embeds across native markdown, external source code docblocks, and Google Drive documents.
<!-- ai:end -->