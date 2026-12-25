---
categories:
- system-architecture
created: '2026-06-20T02:14:00+00:00'
id: local-setup-and-mcp
modified: '2026-12-25T06:22:56.338726+00:00'
tags:
- setup
- deployment
- mcp
- config
title: Local Setup and MCP Configuration
type: leaf
---

# Local Setup and MCP Configuration

This guide provides instructions on how to set up the WikiKnowledge system on your local development machine, run the application backend and frontend, and configure Model Context Protocol (MCP) clients to enable AI assistants to read, update, and search your articles.

---

## 1. Local Setup & Launching

WikiKnowledge is built as a Python package utilizing FastAPI and is managed using the modern package manager `uv`.

### Prerequisites
- Python 3.13 or newer.
- `uv` installed on your machine (`pip install uv` or via standalone installer).

### Installation
Clone the repository and install all dependencies:
```bash
# Clone the repository
git clone <repository-url>
cd WikiKnowledge

# Sync environment and install dependencies
uv sync
```

### Running the Server
The application serves the web UI, a REST API, and the MCP server simultaneously. You can launch it using the Python script.

You can pass command-line arguments to specify a custom knowledge base directory and port:
```bash
uv run python run.py --kb-dir "D:/Path/To/Your/KnowledgeBase" --port 8000
```
### Creating a Knowledge Base
`kbctl init` creates an empty knowledge base with an `overview` article and adds it to `config.json` on the next free port:
```bash
# A folder of markdown files, best next to source code in git
uv run python -m wikiknowledge.tools.kbctl init MyProject D:/path/to/MyProject/knowledge

# One SQLite file with revision history, best for a stand-alone KB shared by several agents
uv run python -m wikiknowledge.tools.kbctl init MyKB D:/path/to/MyKB --sqlite

uv run python -m wikiknowledge.tools.kbctl up MyKB
```
The kind is recognized by the `kb.sqlite` file in the folder, so all launchers and `config.json` treat both the same. See [[src:wikiknowledge/sqlite-storage|SQLite Storage Backend]].

### Services
Once running, the following services are active:
- **Web Interface (SPA)**: [http://localhost:8000/](http://localhost:8000/) — Explore articles, hierarchical category trees, tag clouds, interactive knowledge graphs, edit markdown files, and configure AI settings.
- **REST API Endpoint**: [http://localhost:8000/api](http://localhost:8000/api) — Direct JSON interface for articles, tags, graph nodes, and AI configuration.
- **OpenAPI / Swagger Documentation**: [http://localhost:8000/docs](http://localhost:8000/docs) — Browse, test, and run HTTP request scripts against API endpoints.
- **MCP Server**: `http://localhost:8000/mcp` — Endpoints for AI tool integration.

### Optional AI Integration & Configuration
WikiKnowledge provides optional AI integration via the OpenAI API protocol. You can configure this directly from the web UI by navigating to the **Settings** page in the sidebar.
- **Configuration Storage**: Settings are saved in `[kb_dir]/.settings/ai_config.json`.
- **Environment Injection**: On launch, if `ai_config.json` is present, the system automatically injects the configured URL, API key, and model ID into `os.environ` (e.g., `WIKIKNOWLEDGE_AI_URL`, `OPENAI_API_BASE`), enabling seamless integration across the backend services.

---

## 2. Model Context Protocol (MCP) Integration

Model Context Protocol allows AI agents to directly view, query, and modify the knowledge base. The WikiKnowledge server uses `FastMCP` to provide this functionality, which runs alongside the main web application.

### Configuring MCP Clients

#### Option A: Cursor IDE
Cursor supports connecting to external MCP servers using the SSE transport protocol:
1. Open Cursor settings (`Ctrl+,` or `Cmd+,`).
2. Go to **Features** → **MCP**.
3. Click the **+ Add New MCP Server** button.
4. Configure the form:
   - **Name**: `WikiKnowledge`
   - **Type**: `sse`
   - **URL**: `http://localhost:8000/mcp/sse`
5. Click **Save**. The status indicator should turn green, indicating the IDE has successfully loaded the WikiKnowledge tools.

#### Option B: LM Studio
LM Studio supports connecting to external HTTP/SSE MCP servers.
To add the WikiKnowledge tools to LM Studio:
1. Open the **Tools / MCP** panel in LM Studio.
2. Select **SSE** (or HTTP/SSE) as the connection type.
3. Set the Endpoint URL to the explicit Server-Sent Events route:
   `http://localhost:8000/mcp/sse`
4. Click **Connect** to load the server.

#### Option C: Antigravity Plugin (Direct-on-Disk Stdio MCP)
For zero-port, direct-on-disk access across multiple knowledge bases — including creating new knowledge bases on the fly without starting FastAPI or pre-registering ports — install the bundled plugin from `plugins/antigravity/`. It launches `wikiknowledge.tools.mcp_stdio` via `uv run --directory ${WIKIKNOWLEDGE_DIR}` using a single `WIKIKNOWLEDGE_DIR` plugin variable and coordinates parallel writes with atomic lock files under `.locks/`. See [[antigravity-plugin|Antigravity Plugin & Direct-Disk Multi-KB Stdio MCP]] for setup, Windows copy requirements, and lock-file details.

#### Option D: Claude Code Plugin (Direct-on-Disk Stdio MCP)
The same direct-on-disk server, packaged for Claude Code in `plugins/claude/`. The repository doubles as a plugin marketplace: run `claude plugin marketplace add <checkout>`, then `claude plugin install wikiknowledge@wikiknowledge --config "wikiknowledge_dir=<checkout>"`. See [[claude-plugin|Claude Code Plugin]] for details.

---

## 3. Available MCP Tools

Once configured, the AI agent gains access to the following functions:
- `get_article(article_id)`: Read a full article with its YAML frontmatter metadata and markdown content.
- `list_articles(article_type, tag, category)`: List native articles, filtered by type, tag, or category. Matching articles from connected sources (`src:`/`gdrive:`) are counted in a note, not listed.
- `save_article(article_id, title, article_type, tags, categories, content, base_modified)`: Create or update articles programmatically.
- `update_article(article_id, title, article_type, tags, categories, content, content_patches, base_modified)`: Update an existing article using partial metadata, full content replacement, or diff-match-patch patches.
- `delete_article(article_id)`: Delete articles.
- `move_article(article_id, new_id, title, article_type, tags, categories, content, content_patches, update_links, base_modified)`: Rename an article, update its properties, and update all links to it.
- `get_backlinks(article_id)`: Retrieve a list of all articles linking to the requested ID, and of the items that mention it in a plan connected with the [[wikiplan-plugin|WikiPlan Plugin]].
- `get_category_members(category_id)`: List all articles nested within a given category.
- `get_category_status(category_id)`: Check if a category article's summary is outdated ('dirty') relative to its members.
- `search(query)`: Run full-text search across titles, tags, and contents. With [[embedding-search|embedding search]] enabled, it also lists articles that are similar in meaning.
- `kb_health(max_kb)`: Maintenance report covering load errors, broken wiki-links, unlinked native articles, oversized leaf articles, and frequent search misses.
- `get_all_tags()`: Fetch all tags along with their usage counts.
- `rebuild_index()`: Rebuild the in-memory knowledge index from disk and configured source plugins.
- `list_sources()`: List all configured knowledge sources and their connection status.
- `rescan_sources()`: Re-initialize all sources and completely rebuild the knowledge graph index.
- `get_resource(resource_id)`: Retrieve a media resource (metadata + content) by its unique ID.
- `list_resources()`: List all media resources (metadata, tags, and associations) currently in the knowledge base.
- `upload_resource(resource_id, title, data, is_base64, mime_type, tags, categories, related, description)`: Upload or update a media resource with sidecar metadata (preserves creation date on update).
- `replace_resource(resource_id, data, is_base64, mime_type, title, tags, categories, related, description)`: Replace the file content of an existing media resource, optionally updating metadata while preserving unspecified fields.
- `update_resource(resource_id, title, data, is_base64, mime_type, tags, categories, related, description)`: Update metadata and/or replace file content for an existing media resource.
- `move_resource(resource_id, new_id, update_references)`: Rename a resource and update all references to it.
- `delete_resource(resource_id)`: Delete a media resource and its `.meta` sidecar.

`base_modified` is optional. An agent passes the `modified` value it got from `get_article`, and the change is refused if someone else has changed the article since.

### History Tools (knowledge bases with history, such as [[src:wikiknowledge/sqlite-storage|SQLite]])
- `get_article_history(article_id, limit)`: List the revisions of an article with author and time.
- `get_article_revision(article_id, revision, diff)`: Read an old revision. `diff="previous"` returns what it changed, and `diff="current"` what has changed since.
- `list_deleted_articles()`: List deleted articles that can be brought back.
- `restore_article(article_id, revision, base_modified)`: Return an article to an old revision, or bring back a deleted one if `revision` is omitted. The result is a new revision.

The web UI has the same features under **History** in the article toolbar and **Deleted Articles** in the sidebar.

### Multi-KB Stdio Lifecycle Tools (`wikiknowledge.tools.mcp_stdio` only)
- `list_kbs()`: List configured knowledge bases, disk existence, web server status, and which KB is active.
- `use_kb(kb)`: Open and activate a knowledge base by configured name or direct filesystem path.
- `init_kb(path, name, title, register, backend)`: Create a new knowledge base on disk (`backend="sqlite"` for a SQLite one), seed the `overview` category, activate it, and optionally register it in `config.json` with the next free port.
- `kb_locks()`: Sweep stale locks and list active lock files in the current knowledge base.