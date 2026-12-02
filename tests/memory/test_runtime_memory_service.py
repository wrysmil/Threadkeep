"""运行时记忆领域服务：规范化、唯一匹配、容量与投影。"""

from pathlib import Path

import pytest

from nanobot.memory.database import MemoryDatabase
from nanobot.memory.runtime import (
    RuntimeMemoryError,
    apply_runtime_mutation,
    project_runtime_memory,
)


@pytest.fixture
def db(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def _add(db, content, target="memory", branch=None, branches=None, workspace_id="default"):
    with db.connect() as conn:
        return apply_runtime_mutation(
            conn,
            {"action": "add", "content": content},
            target=target,
            workspace_id=workspace_id,
            branch=branch,
            branches=branches,
        )


def test_add_returns_receipt_with_usage(db):
    receipt = _add(db, "回复先给结论", target="user")
    assert receipt["success"] is True
    assert receipt["target"] == "user"
    assert receipt["entryCount"] == 1
    assert receipt["usage"] == {"used": 18, "limit": 4096}  # 6 个汉字 = 18 字节
    assert receipt["added"] == "回复先给结论"
    assert receipt["entry"]["id"]


def test_duplicate_add_is_reported_without_writing(db):
    _add(db, "文档一律中文")
    receipt = _add(db, "文档一律中文")
    assert receipt["message"] == "Entry already exists (no duplicate added)."
    assert receipt["entryCount"] == 1


def test_whitespace_collapse_makes_two_spellings_identical(db):
    _add(db, "用户是 程序员")
    receipt = _add(db, "  用户是\t程序员  ")
    assert receipt["message"].startswith("Entry already exists")


def test_punctuation_difference_is_a_separate_entry(db):
    _add(db, "用户是程序员")
    receipt = _add(db, "用户是程序员。")
    assert receipt["added"] == "用户是程序员。"
    assert receipt["entryCount"] == 2


def test_user_entry_written_from_project_is_global(db):
    _add(db, "回复先给结论", target="user", workspace_id="ws-project")
    with db.connect() as conn:
        rows = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None
        )
    assert [row.content for row in rows] == ["回复先给结论"]


def test_replace_requires_unique_match(db):
    _add(db, "文档一律中文")
    _add(db, "文档一律英文")
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="唯一"):
        apply_runtime_mutation(
            conn,
            {"action": "replace", "old_text": "文档一律", "content": "文档一律日文"},
            target="memory",
            workspace_id="default",
        )


def test_replace_keeps_importance_when_omitted(db):
    with db.connect() as conn:
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": "旧规则", "importance": "critical"},
            target="memory",
            workspace_id="default",
        )
        receipt = apply_runtime_mutation(
            conn,
            {"action": "replace", "old_text": "旧规则", "content": "新规则"},
            target="memory",
            workspace_id="default",
        )
    assert receipt["replaced"] == {"from": "旧规则", "to": "新规则"}
    assert receipt["importance"] == "critical"


def test_remove_requires_existing_entry(db):
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="找不到"):
        apply_runtime_mutation(
            conn,
            {"action": "remove", "old_text": "不存在"},
            target="memory",
            workspace_id="default",
        )


def test_remove_deletes_and_reports(db):
    _add(db, "临时规则")
    with db.connect() as conn:
        receipt = apply_runtime_mutation(
            conn,
            {"action": "remove", "old_text": "临时规则"},
            target="memory",
            workspace_id="default",
        )
        remaining = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch=None
        )
    assert receipt["removed"] == "临时规则"
    assert receipt["entryCount"] == 0
    assert remaining == []


def test_capacity_is_enforced_before_writing(db):
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="容量"):
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": "a" * 4500},
            target="user",
            workspace_id="default",
        )


def test_branch_scope_filters_projection(db):
    _add(db, "只在 feature 分支", branch="main", branches=["feature/x"])
    with db.connect() as conn:
        on_main = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch="main"
        )
        on_feature = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch="feature/x"
        )
        detached = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch=None
        )
    assert [row.content for row in on_main] == []
    assert [row.content for row in on_feature] == ["只在 feature 分支"]
    assert [row.content for row in detached] == ["只在 feature 分支"]


def test_revision_changes_after_mutation(db):
    first = _add(db, "甲")
    second = _add(db, "乙")
    assert first["revision"] != second["revision"]


def test_rejects_unknown_action_and_target(db):
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="action"):
        apply_runtime_mutation(conn, {"action": "upsert"}, target="memory", workspace_id="default")
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="target"):
        apply_runtime_mutation(conn, {"action": "add", "content": "x"}, target="episode", workspace_id="default")


def test_branches_rejected_for_user_target(db):
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="branches"):
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": "偏好"},
            target="user",
            workspace_id="default",
            branches=["main"],
        )
