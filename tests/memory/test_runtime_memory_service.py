"""运行时记忆领域服务：规范化、唯一匹配、容量与投影。"""

from pathlib import Path
from sqlite3 import IntegrityError

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import MemoryType, RuntimeMemoryEntry, RuntimeMemoryTarget
from threadkeep.memory.repository import add_runtime_memory
from threadkeep.memory.runtime import (
    RuntimeMemoryError,
    apply_runtime_mutation,
    project_runtime_memory,
)
from threadkeep.memory.semantic_recall import recall_semantic


@pytest.fixture
def db(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def _add(
    db, content, target="memory", branch=None, branches=None, workspace_id="default",
    importance="normal",
):
    with db.connect() as conn:
        return apply_runtime_mutation(
            conn,
            {"action": "add", "content": content, "importance": importance},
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


def test_profile_compacts_duplicate_legacy_records_without_moving_private_memory(db):
    repeated = "用户偏好" * 70 + "。"
    critical = _add(db, repeated, target="user", importance="critical")
    legacy = {
        "leading": " " + repeated,
        "trailing": repeated + " ",
        "tab": "\t" + repeated,
    }
    with db.connect() as conn:
        for entry_id, content in legacy.items():
            add_runtime_memory(conn, RuntimeMemoryEntry(
                id=entry_id, target=RuntimeMemoryTarget.USER, content=content
            ))

    pending = "项目周三同步" * 60 + "。"
    receipt = _add(db, pending, target="user")
    assert receipt["usage"]["used"] <= 4096 * 7 // 10
    assert receipt["maintenance"]["kind"] == "profile_compaction"
    assert set(receipt["maintenance"]["compactedEntryIds"]) == set(legacy)
    with db.connect() as conn:
        rows = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None
        )
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
    original = next(row for row in rows if row.id == critical["entry"]["id"])
    assert original.content == repeated and original.importance.value == "critical"
    assert {row.content for row in rows} == {repeated, pending}


def test_profile_overflow_keeps_the_same_qualifier_on_each_distinct_record(db):
    qualifier = "仅限Threadkeep项目，" + "核对" * 130 + "。"
    profiles = [
        "用 uv 管理 Python。",
        "用 npm 管理前端。",
        "用 Rust 核对构建。",
        "用 SQLite 保存索引。",
    ]
    expected = [prefix + qualifier for prefix in profiles]
    for content in expected:
        _add(db, content, target="user")
    with pytest.raises(RuntimeMemoryError, match="容量"):
        _add(db, "用户补充一条新的工作偏好" * 30, target="user")
    with db.connect() as conn:
        rows = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None
        )
    assert [row.content for row in rows] == expected


def test_profile_pending_record_cannot_replace_an_existing_profile_during_compaction(db):
    content = "用户偏好" * 200
    with db.connect() as conn:
        add_runtime_memory(conn, RuntimeMemoryEntry(
            id="legacy", target=RuntimeMemoryTarget.USER, content=" " + content
        ))
    with pytest.raises(RuntimeMemoryError, match="容量"):
        _add(db, content, target="user")
    with db.connect() as conn:
        rows = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None
        )
    assert [(row.id, row.content) for row in rows] == [("legacy", " " + content)]


def test_profile_returns_error_when_exact_coverage_cannot_free_space(db):
    initial = _add(db, "甲" * 1100, target="user", importance="critical")
    with pytest.raises(RuntimeMemoryError, match="容量"):
        _add(db, "乙" * 400, target="user")
    with db.connect() as conn:
        rows = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None
        )
    assert [row.id for row in rows] == [initial["entry"]["id"]]


def test_working_overflow_recalls_archived_rules_in_the_same_workspace(db):
    contents = {
        "critical": "critical " * 220,
        "branch": "isolated " * 220,
        "normal": "use documentation " * 110,
        "old_low": "archivable rule " * 140,
        "new_low": "another rule " * 130,
    }
    _add(db, contents["critical"], workspace_id="project", importance="critical")
    _add(db, contents["branch"], workspace_id="project", branches=["feature"])
    _add(db, contents["normal"], workspace_id="project")
    old = _add(db, contents["old_low"], workspace_id="project", importance="low")
    new = _add(db, contents["new_low"], workspace_id="project", importance="low")
    receipt = _add(db, "pending " * 140, workspace_id="project")

    assert receipt["usage"]["used"] <= 10 * 1024 * 7 // 10
    assert [
        item["runtimeEntryId"] for item in receipt["maintenance"]["archived"]
    ] == [old["entry"]["id"], new["entry"]["id"]]
    matches = recall_semantic(db, "archivable", mode="keyword", workspace_ids=("project",))
    assert [match.content for match, _ in matches] == [contents["old_low"].strip()]
    assert matches[0][0].type == MemoryType.RULE
    assert not recall_semantic(db, "archivable", mode="keyword", workspace_ids=("other",))
    with db.connect() as conn:
        visible = project_runtime_memory(
            conn, target="memory", workspace_ids=("project",), branch="feature"
        )
    assert {row.content for row in visible} == {
        contents["critical"].strip(), contents["branch"].strip(),
        contents["normal"].strip(), ("pending " * 140).strip(),
    }


def test_overflow_rolls_back_archives_if_final_runtime_insert_fails(db):
    original = _add(db, "archivable " * 500, importance="low")
    _add(db, "important " * 300, importance="critical")
    with db.connect() as conn:
        conn.execute(
            "CREATE TRIGGER reject_pending BEFORE INSERT ON runtime_memory "
            "WHEN new.content LIKE 'blocked%' BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
    with db.connect() as conn:
        with pytest.raises(RuntimeMemoryError, match="容量"):
            apply_runtime_mutation(
                conn,
                {"action": "add", "content": "pending " * 1000},
                target="memory",
                workspace_id="default",
            )
        with pytest.raises(IntegrityError, match="test failure"):
            apply_runtime_mutation(
                conn,
                {"action": "add", "content": "blocked " * 350},
                target="memory",
                workspace_id="default",
            )
        rows = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch=None
        )
        assert original["entry"]["id"] in {row.id for row in rows}
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0


def test_working_overflow_keeps_protected_rules_above_the_soft_target(db):
    pinned = _add(db, "critical " * 850, importance="critical")
    archived = _add(db, "archivable " * 120, importance="low")
    receipt = _add(db, "pending " * 215)

    maintenance = receipt["maintenance"]
    assert maintenance["targetBytes"] == receipt["usage"]["used"]
    assert 10 * 1024 * 7 // 10 < receipt["usage"]["used"] <= 10 * 1024
    assert maintenance["archived"][0]["runtimeEntryId"] == archived["entry"]["id"]
    with db.connect() as conn:
        rows = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch=None
        )
    assert [row.id for row in rows] == [pinned["entry"]["id"], receipt["entry"]["id"]]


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
