"""runtime_memory 仓储层读写。"""

from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import RuntimeMemoryEntry, RuntimeMemoryTarget
from threadkeep.memory.repository import (
    add_runtime_memory,
    delete_runtime_memory,
    list_runtime_memory,
    update_runtime_memory,
)


@pytest.fixture
def db(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def _entry(memory_id: str, content: str, workspace_id: str = "default") -> RuntimeMemoryEntry:
    return RuntimeMemoryEntry(
        id=memory_id,
        target=RuntimeMemoryTarget.MEMORY,
        content=content,
        workspace_id=workspace_id,
    )


def test_add_then_list_filters_by_target_and_scope(db: MemoryDatabase):
    with db.connect() as conn:
        add_runtime_memory(conn, _entry("1", "文档一律中文", "default"))
        add_runtime_memory(conn, _entry("2", "项目甲规则", "ws-a"))
        rows = list_runtime_memory(conn, target="memory", workspace_ids=("default", "ws-a"))
        other = list_runtime_memory(conn, target="memory", workspace_ids=("ws-b",))
    assert [row.id for row in rows] == ["1", "2"]
    assert other == []


def test_update_writes_all_fields(db: MemoryDatabase):
    with db.connect() as conn:
        add_runtime_memory(conn, _entry("1", "旧内容"))
        changed = _entry("1", "新内容")
        changed.importance = changed.importance.CRITICAL
        update_runtime_memory(conn, changed)
        stored = list_runtime_memory(conn, target="memory", workspace_ids=("default",))[0]
    assert stored.content == "新内容"
    assert stored.importance.value == "critical"


def test_delete_removes_only_that_id(db: MemoryDatabase):
    with db.connect() as conn:
        add_runtime_memory(conn, _entry("1", "甲"))
        add_runtime_memory(conn, _entry("2", "乙"))
        delete_runtime_memory(conn, "1")
        remaining = list_runtime_memory(conn, target="memory", workspace_ids=("default",))
    assert [row.id for row in remaining] == ["2"]


def test_branches_round_trip(db: MemoryDatabase):
    with db.connect() as conn:
        entry = _entry("1", "只在 feature 分支")
        entry.branches = ["feature/x"]
        add_runtime_memory(conn, entry)
        stored = list_runtime_memory(conn, target="memory", workspace_ids=("default",))[0]
    assert stored.branches == ["feature/x"]


def test_empty_scope_returns_nothing(db: MemoryDatabase):
    with db.connect() as conn:
        add_runtime_memory(conn, _entry("1", "甲"))
        assert list_runtime_memory(conn, target="memory", workspace_ids=()) == []
