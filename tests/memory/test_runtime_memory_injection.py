"""运行时记忆的 system prompt 投影。"""

from pathlib import Path

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.runtime import (
    apply_runtime_mutation,
    render_runtime_memory_section,
)


def _db(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def test_section_lists_profile_then_rules(tmp_path):
    db = _db(tmp_path)
    with db.connect() as conn:
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": "回复先给结论"},
            target="user",
            workspace_id="default",
        )
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": "文档一律中文"},
            target="memory",
            workspace_id="default",
        )
        section = render_runtime_memory_section(
            conn, workspace_ids=("default",), branch="main"
        )
    assert section.index("回复先给结论") < section.index("文档一律中文")
    assert "## 运行时记忆" in section
    assert "### 用户画像" in section
    assert "### 工作规则" in section
    assert "不是当前指令" in section


def test_section_is_empty_when_no_entries(tmp_path):
    db = _db(tmp_path)
    with db.connect() as conn:
        assert (
            render_runtime_memory_section(conn, workspace_ids=("default",), branch=None)
            == ""
        )


def test_section_respects_workspace_isolation(tmp_path):
    db = _db(tmp_path)
    with db.connect() as conn:
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": "项目甲规则"},
            target="memory",
            workspace_id="ws-a",
        )
        other = render_runtime_memory_section(
            conn, workspace_ids=("default", "ws-b"), branch=None
        )
        mine = render_runtime_memory_section(
            conn, workspace_ids=("default", "ws-a"), branch=None
        )
    assert other == ""
    assert "项目甲规则" in mine


def test_section_hides_branch_scoped_rules_elsewhere(tmp_path):
    db = _db(tmp_path)
    with db.connect() as conn:
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": "只在 release 生效"},
            target="memory",
            workspace_id="default",
            branches=["release"],
        )
        on_main = render_runtime_memory_section(
            conn, workspace_ids=("default",), branch="main"
        )
        on_release = render_runtime_memory_section(
            conn, workspace_ids=("default",), branch="release"
        )
    assert on_main == ""
    assert "只在 release 生效" in on_release


def test_section_annotates_importance_and_branch_scope(tmp_path):
    """注入必须带上重要度：否则关键规则和一般规则在模型眼里没有区别。"""
    from threadkeep.memory.models import RuntimeMemoryEntry, RuntimeMemoryImportance, RuntimeMemoryTarget
    from threadkeep.memory.repository import add_runtime_memory

    db = _db(tmp_path)
    with db.connect() as conn:
        add_runtime_memory(
            conn,
            RuntimeMemoryEntry(
                id="c1",
                target=RuntimeMemoryTarget.MEMORY,
                content="必须用中文写文档",
                importance=RuntimeMemoryImportance.CRITICAL,
                branches=["main"],
            ),
        )
        section = render_runtime_memory_section(
            conn, workspace_ids=("default",), branch="main"
        )
    assert "- [critical] 必须用中文写文档（仅分支 main）" in section
