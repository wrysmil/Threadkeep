"""runtime_memory Agent 工具：入参校验与作用域解析。"""

from pathlib import Path

import pytest

from threadkeep.agent.tools.context import RequestContext, ToolContext, request_context
from threadkeep.agent.tools.runtime_memory import RuntimeMemoryTool
from threadkeep.memory.database import MemoryDatabase


@pytest.fixture
def database(tmp_path: Path) -> MemoryDatabase:
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    return db


def _tool(database: MemoryDatabase, *, scope=("default", "main"), enabled=None) -> RuntimeMemoryTool:
    attributes: dict[str, object] = {
        "runtime_memory_database": lambda: database,
        "runtime_memory_scope": lambda: scope,
    }
    if enabled is not None:
        attributes["runtime_memory_write_enabled"] = enabled
    return RuntimeMemoryTool.create(
        ToolContext(config=object(), workspace=str(database.workspace), attributes=attributes)  # type: ignore[arg-type]
    )


async def _run(tool: RuntimeMemoryTool, **kwargs):
    with request_context(
        RequestContext(channel="webui", chat_id="c1", session_key="webui:c1")
    ):
        return await tool.execute(**kwargs)


async def test_add_writes_user_profile(database):
    result = await _run(_tool(database), action="add", target="user", content="回复先给结论")
    assert not result.is_error
    assert "Entry added" in result
    assert '"entryCount": 1' in result


async def test_missing_content_returns_actionable_error(database):
    result = await _run(_tool(database), action="add", target="user")
    assert result.is_error
    assert "content" in str(result)


async def test_branches_rejected_for_user_target(database):
    result = await _run(_tool(database), action="add", target="user", content="偏好", branches=["main"])
    assert result.is_error
    assert "branches" in str(result)


async def test_replace_uses_old_text(database):
    tool = _tool(database)
    await _run(tool, action="add", target="memory", content="旧规则")
    result = await _run(tool, action="replace", target="memory", old_text="旧规则", content="新规则")
    assert not result.is_error
    assert '"to": "新规则"' in result.replace("\u4e00", "\u4e00") or "新规则" in result


async def test_remove_reports_missing_entry(database):
    result = await _run(_tool(database), action="remove", target="memory", old_text="不存在")
    assert result.is_error
    assert "找不到" in str(result)


def test_tool_is_hidden_when_memory_write_disabled(database):
    ctx = ToolContext(
        config=object(),  # type: ignore[arg-type]
        workspace=str(database.workspace),
        attributes={
            "runtime_memory_database": lambda: database,
            "runtime_memory_write_enabled": lambda: False,
        },
    )
    assert RuntimeMemoryTool.enabled(ctx) is False


def test_tool_enabled_by_default_when_database_present(database):
    ctx = ToolContext(
        config=object(),  # type: ignore[arg-type]
        workspace=str(database.workspace),
        attributes={"runtime_memory_database": lambda: database},
    )
    assert RuntimeMemoryTool.enabled(ctx) is True


async def test_missing_database_returns_error():
    tool = RuntimeMemoryTool(None, lambda: ("default", None))
    result = await _run(tool, action="add", target="memory", content="x")
    assert result.is_error
    assert "不可用" in str(result)


async def test_tool_is_awaitable_through_registry(database):
    """锁住执行契约：注册表用 ``await tool.execute(...)`` 调用。

    回归守卫：``execute`` 若改回同步 def，这里会拿到 TypeError 而不是回执，
    而直接调用 ``tool.execute()`` 的用例发现不了。
    """
    from threadkeep.agent.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_tool(database))
    with request_context(
        RequestContext(channel="webui", chat_id="c1", session_key="webui:c1")
    ):
        result = await registry.execute(
            "runtime_memory",
            {"action": "add", "target": "memory", "content": "注册表调用路径"},
        )
    assert not result.is_error, str(result)
    assert '"Entry added."' in result


async def test_add_attaches_written_receipt(database):
    result = await _run(_tool(database), action="add", target="user", content="回复先给结论")
    assert not result.is_error
    receipt = result.receipt
    assert receipt is not None
    assert receipt["layer"] == "runtime"
    assert receipt["action"] == "add"
    assert receipt["status"] == "written"
    assert receipt["summary"] == "回复先给结论"
    assert receipt["target"] == "user"
    assert receipt["memory_id"]


async def test_duplicate_add_attaches_unchanged_receipt(database):
    tool = _tool(database)
    await _run(tool, action="add", target="user", content="回复先给结论")
    result = await _run(tool, action="add", target="user", content="回复先给结论")
    assert not result.is_error
    assert result.receipt["status"] == "unchanged"
    assert result.receipt["summary"] == "回复先给结论"


async def test_identical_replace_attaches_unchanged_receipt(database):
    tool = _tool(database)
    await _run(tool, action="add", target="user", content="回复先给结论")
    result = await _run(
        tool,
        action="replace",
        target="user",
        old_text="回复先给结论",
        content="回复先给结论",
    )
    assert not result.is_error
    assert result.receipt["status"] == "unchanged"


async def test_remove_attaches_removed_summary(database):
    tool = _tool(database)
    await _run(tool, action="add", target="memory", content="旧规则")
    result = await _run(tool, action="remove", target="memory", old_text="旧规则")
    assert result.receipt["status"] == "written"
    assert result.receipt["summary"] == "旧规则"


async def test_failed_write_attaches_failed_receipt(database):
    result = await _run(_tool(database), action="add", target="user")
    assert result.is_error
    assert result.receipt["status"] == "failed"
    assert result.receipt["summary"]
