"""runtime_memory 表结构与升级行为。"""

from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Episode, Memory, ScratchpadEntry
from threadkeep.memory.repository import (
    add_episode,
    add_memory,
    get_episode,
    get_memory,
    get_scratchpad,
    upsert_scratchpad,
)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    return tmp_path


def test_runtime_memory_table_exists(workspace: Path):
    db = MemoryDatabase(workspace)
    db.init_schema()
    with db.connect() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(runtime_memory)")}
    assert columns == {
        "id", "target", "content", "importance",
        "workspace_id", "branches", "created_at", "updated_at",
    }


def test_duplicate_content_in_same_scope_is_rejected(workspace: Path):
    db = MemoryDatabase(workspace)
    db.init_schema()
    row = ("a", "user", "回复先给结论", "normal", "default", "[]", "t0", "t0")
    duplicate = ("b", "user", "回复先给结论", "low", "default", "[]", "t1", "t1")
    with db.connect() as conn:
        conn.execute("INSERT INTO runtime_memory VALUES (?,?,?,?,?,?,?,?)", row)
        with pytest.raises(Exception):
            conn.execute("INSERT INTO runtime_memory VALUES (?,?,?,?,?,?,?,?)", duplicate)


def test_init_schema_is_idempotent_and_keeps_existing_rows(workspace: Path):
    """升级不能动已有记忆行：重跑建表只加新表。"""
    db = MemoryDatabase(workspace)
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO memories (id, content, created_at, updated_at) "
            "VALUES ('m1', '旧记忆', 't0', 't0')"
        )
    db.init_schema()
    with db.connect() as conn:
        kept = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    assert kept == 1


def test_schema_version_is_bumped(workspace: Path):
    db = MemoryDatabase(workspace)
    db.init_schema()
    with db.connect() as conn:
        version = conn.execute(
            "SELECT value FROM _schema_meta WHERE key = 'version'"
        ).fetchone()[0]
    assert version == "5"


def test_upgrade_from_v4_preserves_semantic_facts_and_legacy_rows(workspace: Path):
    db = MemoryDatabase(workspace)
    db.init_schema()
    with db.connect() as conn:
        conn.execute("DROP TABLE memory_relations")
        conn.execute("UPDATE _schema_meta SET value = '4' WHERE key = 'version'")
        add_episode(conn, Episode("ep1", "session", "历史情节", "t0", "t1"))
        upsert_scratchpad(conn, ScratchpadEntry(user_id="user", workspace_id="default", updated_at="t1"))
        add_memory(conn, Memory("m1", "历史事实", "t0", source_episode_id="ep1"))

    db.ensure_schema()

    with db.connect() as conn:
        assert conn.execute("SELECT value FROM _schema_meta WHERE key = 'version'").fetchone()[0] == "5"
        assert conn.execute("SELECT COUNT(*) FROM memory_relations").fetchone()[0] == 0
        memory = get_memory(conn, "m1")
        assert memory is not None and memory.source_episode_id == "ep1"
        assert get_episode(conn, "ep1") is not None
        assert get_scratchpad(conn, "user", "default") is not None
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
