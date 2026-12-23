# WikiKnowledge Plugin Rules

- When reading or modifying a WikiKnowledge knowledge base (any directory with `articles/`, `categories/`, and `media/`, or with a `kb.sqlite` file), use the `wikiknowledge` MCP tools (`use_kb`, `init_kb`, `save_article`, `update_article`, `delete_article`, `move_article`, `move_resource`, etc.) instead of editing article files directly so lock files under `.locks/`, the in-memory index, and `.locks/kb.rev` stay consistent.
- Never overwrite or delete content inside `<!-- human:start -->` ... `<!-- human:end -->` blocks. Only update `<!-- ai:start -->` ... `<!-- ai:end -->` blocks when refreshing summaries.
- If a write fails with a lock error, do not bypass the lock with raw file edits — check active locks with `kb_locks` and report who holds it or retry later.
- Do not bypass virtual source articles (`src:*` or `gdrive:*`) with direct saves; only metadata updates on bidirectional `gdrive:*` articles are supported.
