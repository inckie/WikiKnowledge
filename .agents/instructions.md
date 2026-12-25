# WikiKnowledge Agent Instructions

WikiKnowledge is a hierarchical knowledge graph construction system built over markdown files, utilizing FastAPI for the backend and plain JavaScript for the frontend.

The project contains an embedded knowledge base in the `knowledge/` directory, which holds both an in-depth overview of the system and detailed technical design documentation.

## Learning about the system
When connected, AI agents should use the project's own `wikiknowledge` MCP server tools (e.g., `get_article`, `list_articles`, `search`) to read and learn about the system from this embedded knowledge base. If the MCP server is not available, you should use standard file access tools as a fallback to read the markdown files directly from `knowledge/articles/` and `knowledge/categories/`.

## Updating the Knowledge Base (CRITICAL)
Whenever you implement changes, modify the architecture, or add new features to the WikiKnowledge codebase, **you must update the corresponding articles in the knowledge base.** Keeping this base up-to-date is a critical part of your workflow.

- We only need the **current, up-to-date status** of the system.
- Do NOT add changelogs, diffs, or walkthroughs of completed steps to the knowledge base. Simply modify the existing articles (or create new ones if necessary) so they accurately reflect the true current state of the system.

## Planned work
What should change in WikiKnowledge is planned in `.agents/plans`, a [WikiPlan](https://github.com/inckie/WikiPlan) plan. Change it with the `wikiplan` MCP tools if they are available. Otherwise read the files in `.agents/plans/items/`, and leave changes to someone who has the tools.

- The knowledge base says what is true now, and the plan what should change. Do not copy one into the other. Link from an article to an item with `[[src:plan/WK-12]]`, and from an item to an article with `[[article-id]]`.
- `get_backlinks` lists the plan items that mention an article.
