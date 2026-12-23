import json
import os
from datetime import datetime, timezone

import pytest

from wikiknowledge.core.locks import KBLockManager
from wikiknowledge.storage.models import ArticleMeta, ArticleType
from wikiknowledge.tools.mcp_stdio import create_stdio_mcp_server


async def _call(mcp, tool_name: str, args: dict | None = None) -> str:
    res = await mcp.call_tool(tool_name, args or {})
    if isinstance(res, tuple):
        return res[0][0].text
    if isinstance(res, list):
        return res[0].text
    return str(res)


@pytest.mark.asyncio
async def test_init_kb_and_register_next_port(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "existing": {
                        "kb_dir": str(tmp_path / "existing-kb"),
                        "port": 8010,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "existing-kb").mkdir()

    new_kb_dir = tmp_path / "new-kb"
    mcp, mgr = create_stdio_mcp_server(config_path=config_path, client_name="test-plugin")

    out = await _call(
        mcp,
        "init_kb",
        {"path": str(new_kb_dir), "name": "NewKB", "title": "New Knowledge", "register": True},
    )
    assert "Initialized and activated knowledge base 'NewKB'" in out
    assert "Seeded categories/overview.md." in out
    assert "port 8011" in out

    assert (new_kb_dir / "articles").is_dir()
    assert (new_kb_dir / "categories" / "overview.md").is_file()
    assert (new_kb_dir / "media").is_dir()
    assert (new_kb_dir / ".locks").is_dir()

    overview_text = (new_kb_dir / "categories" / "overview.md").read_text(encoding="utf-8")
    assert "<!-- human:start -->" in overview_text
    assert "<!-- ai:start -->" in overview_text
    assert "New Knowledge" in overview_text

    saved_cfg = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved_cfg["knowledge_bases"]["NewKB"]["port"] == 8011

    listing = await _call(mcp, "list_kbs")
    assert "NewKB [ACTIVE]" in listing
    assert "existing" in listing


@pytest.mark.asyncio
async def test_use_kb_by_name_and_path_and_crud_with_locks(tmp_path, monkeypatch):
    monkeypatch.setattr("wikiknowledge.tools.mcp_stdio._server_status", lambda kb: "stopped")

    kb_a = tmp_path / "kb-a"
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"knowledge_bases": {}}), encoding="utf-8")

    mcp, mgr = create_stdio_mcp_server(config_path=config_path, client_name="test-plugin")
    await _call(mcp, "init_kb", {"path": str(kb_a), "name": "KBA", "register": True})

    # Create, read, update, move, delete
    save_res = await _call(
        mcp,
        "save_article",
        {
            "article_id": "alpha",
            "title": "Alpha",
            "article_type": "leaf",
            "tags": ["test"],
            "categories": ["overview"],
            "content": "Initial body",
        },
    )
    assert "Created article 'alpha'" in save_res
    rev_after_save = KBLockManager(kb_a).read_revision()
    assert rev_after_save is not None

    got = await _call(mcp, "get_article", {"article_id": "alpha"})
    assert "Initial body" in got

    upd = await _call(mcp, "update_article", {"article_id": "alpha", "content": "Updated body"})
    assert "Updated article 'alpha'" in upd
    assert KBLockManager(kb_a).read_revision() != rev_after_save

    # Simulate an external live PID holding the lock on 'alpha'
    other_pid = os.getpid() + 55555
    monkeypatch.setattr("wikiknowledge.core.locks._pid_alive", lambda pid: pid == other_pid)
    lock_file = kb_a / ".locks" / "articles" / "alpha.lock"
    lock_file.write_text(
        json.dumps(
            {
                "target": "alpha",
                "pid": other_pid,
                "client": "web-ui",
                "acquired_at": datetime.now(timezone.utc).isoformat(),
                "ttl_seconds": 300.0,
            }
        ),
        encoding="utf-8",
    )

    locked_res = await _call(mcp, "update_article", {"article_id": "alpha", "content": "Blocked"})
    assert "Error:" in locked_res
    assert "web-ui" in locked_res
    assert str(other_pid) in locked_res

    locks_out = await _call(mcp, "kb_locks")
    assert "alpha" in locks_out
    assert "web-ui" in locks_out

    # Remove lock, move and delete
    lock_file.unlink()
    move_res = await _call(mcp, "move_article", {"article_id": "alpha", "new_id": "beta"})
    assert "Moved article 'alpha' to 'beta'" in move_res

    del_res = await _call(mcp, "delete_article", {"article_id": "beta"})
    assert "Deleted article 'beta'" in del_res

    # Switch by name and by path
    switch_name = await _call(mcp, "use_kb", {"kb": "KBA"})
    assert "Active knowledge base: 'KBA'" in switch_name
    switch_path = await _call(mcp, "use_kb", {"kb": str(kb_a)})
    assert str(kb_a.resolve()) in switch_path


@pytest.mark.asyncio
async def test_external_revision_bump_triggers_reload(tmp_path, monkeypatch):
    monkeypatch.setattr("wikiknowledge.tools.mcp_stdio._server_status", lambda kb: "stopped")
    kb_dir = tmp_path / "kb-sync"
    mcp, mgr = create_stdio_mcp_server(
        config_path=tmp_path / "config.json", client_name="test-plugin"
    )
    await _call(mcp, "init_kb", {"path": str(kb_dir), "name": "SyncKB"})

    # Write a new article directly on disk and bump kb.rev externally
    (kb_dir / "articles" / "external.md").write_text(
        "---\nid: external\ntitle: External Note\ntype: leaf\ntags: []\ncategories: []\n---\nHello from disk.\n",
        encoding="utf-8",
    )
    KBLockManager(kb_dir, client="web-ui").bump_revision()

    out = await _call(mcp, "use_kb", {"kb": str(kb_dir)})
    assert "loaded/reloaded" in out
    article = await _call(mcp, "get_article", {"article_id": "external"})
    assert "Hello from disk." in article


@pytest.mark.asyncio
async def test_opening_registered_kb_by_path_uses_its_configured_name(tmp_path, monkeypatch):
    monkeypatch.setattr("wikiknowledge.tools.mcp_stdio._server_status", lambda kb: "stopped")
    kb_dir = tmp_path / "repo" / "knowledge"
    kb_dir.mkdir(parents=True)
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"knowledge_bases": {"BattleAR": {"kb_dir": str(kb_dir), "port": 8010}}}),
        encoding="utf-8",
    )
    mcp, _ = create_stdio_mcp_server(config_path=config_path, client_name="test-plugin")

    assert "Active knowledge base: 'BattleAR'" in await _call(mcp, "use_kb", {"kb": str(kb_dir)})


@pytest.mark.asyncio
async def test_reopening_unregistered_kb_by_path_keeps_its_name(tmp_path):
    kb_dir = tmp_path / "knowledge"
    mcp, _ = create_stdio_mcp_server(
        config_path=tmp_path / "config.json", client_name="test-plugin"
    )
    await _call(mcp, "init_kb", {"path": str(kb_dir), "name": "Notes"})

    assert "Active knowledge base: 'Notes'" in await _call(mcp, "use_kb", {"kb": str(kb_dir)})


@pytest.mark.asyncio
async def test_source_articles_are_explained_in_counts(tmp_path):
    kb_dir = tmp_path / "knowledge"
    mcp, mgr = create_stdio_mcp_server(
        config_path=tmp_path / "config.json", client_name="test-plugin"
    )
    await _call(mcp, "init_kb", {"path": str(kb_dir), "name": "Notes"})
    assert "Not listed" not in await _call(mcp, "list_articles")

    meta = ArticleMeta(
        id="src:demo/thing",
        title="Thing",
        type=ArticleType.LEAF,
        tags=["code"],
        categories=["overview"],
    )
    mgr.active.index.rebuild_article(meta.id, meta, "")

    opened = await _call(mcp, "use_kb", {"kb": str(kb_dir)})
    assert "2 article(s): 1 native, 1 from sources" in opened
    assert "Not listed: 1 matching" in await _call(mcp, "list_articles")
    only_source = await _call(mcp, "list_articles", {"tag": "code"})
    assert only_source.startswith("No articles found.")
    assert "Not listed: 1 matching" in only_source
    assert "Not listed" not in await _call(mcp, "list_articles", {"article_type": "category"})
