"""记忆空间容器：建表、默认空间、归属与计数。"""

from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory, MemoryType
from threadkeep.memory.repository import (
    add_memory,
    count_memories_by_space,
    ensure_default_space,
    get_memory,
    list_memory_spaces,
)


@pytest.fixture
def db(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def _memory(memory_id: str, *, workspace_id: str = "default", space_id: str = "") -> Memory:
    return Memory(
        id=memory_id,
        content=f"内容 {memory_id}",
        created_at="2026-11-30T00:00:00+00:00",
        updated_at="2026-11-30T00:00:00+00:00",
        type=MemoryType.FACT,
        workspace_id=workspace_id,
        space_id=space_id,
    )


def test_ensure_default_space_is_idempotent(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        first = ensure_default_space(conn, "default")
        second = ensure_default_space(conn, "default")
        assert first.id == second.id == "space-default:default"
        assert first.is_default is True
        assert len(list_memory_spaces(conn, "default")) == 1


def test_default_space_backfills_legacy_memories(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        add_memory(conn, _memory("m-legacy"))
        space = ensure_default_space(conn, "default")
        assert get_memory(conn, "m-legacy").space_id == space.id


def test_default_space_backfills_memories_written_after_creation(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        space = ensure_default_space(conn, "default")
        add_memory(conn, _memory("m-late"))
        assert get_memory(conn, "m-late").space_id == ""
        ensure_default_space(conn, "default")
        assert get_memory(conn, "m-late").space_id == space.id


def test_spaces_are_scoped_to_workspace(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        ensure_default_space(conn, "default")
        ensure_default_space(conn, "proj-a")
        assert {s.workspace_id for s in list_memory_spaces(conn)} == {"default", "proj-a"}
        assert len(list_memory_spaces(conn, "proj-a")) == 1


def test_count_memories_by_space(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        space = ensure_default_space(conn, "default")
        add_memory(conn, _memory("m1", space_id=space.id))
        add_memory(conn, _memory("m2", space_id=space.id))
        assert count_memories_by_space(conn, "default") == {space.id: 2}
