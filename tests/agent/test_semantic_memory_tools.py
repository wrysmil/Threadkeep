from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from threadkeep.agent.tools.context import RequestContext, ToolContext, request_context
from threadkeep.agent.tools.loader import ToolLoader
from threadkeep.agent.tools.memory_admin import (
    AddMemoryTool,
    MemoryDeleteTool,
    MemoryForgetTool,
    MemoryRememberTool,
)
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory, MemoryPriority, MemoryType
from threadkeep.memory.repository import add_memory, current_memory_sql, get_current_memory, get_memory
from threadkeep.webui.memory_services import MemoryServices


@pytest.fixture
def services(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    database = MemoryDatabase(workspace)
    database.init_schema()
    return MemoryServices(workspace_id="test-workspace", database=database)


def _seed(services: MemoryServices) -> Memory:
    memory = Memory(
        id=uuid.uuid4().hex,
        content="用户偏好使用 uv 管理 Python 依赖",
        created_at=datetime.now(timezone.utc).isoformat(),
        type=MemoryType.PREFERENCE,
        priority=MemoryPriority.LONG_TERM,
        source="manual",
        importance_score=0.8,
        scope="global",
        workspace_id=services.workspace_id,
    )
    with services.database.connect() as conn:
        add_memory(conn, memory)
    return memory


@pytest.mark.asyncio
async def test_memory_remember_alias_uses_same_idempotent_writer(services):
    tool = MemoryRememberTool(services)
    first = await tool.execute(content="用户偏好简洁回复", type="preference")
    second = await tool.execute(content="用户偏好简洁回复", type="preference")
    assert "已记住" in first
    assert "重复" in second or "已经" in second


@pytest.mark.asyncio
async def test_memory_forget_previews_then_soft_forgets_exact_id(services):
    memory = _seed(services)
    tool = MemoryForgetTool(services)
    preview = await tool.execute(id=memory.id)
    token = preview.split("confirm_token=", 1)[1].strip()
    assert memory.content in preview

    result = await tool.execute(id=memory.id, confirm_token=token)
    assert "已遗忘" in result
    with services.database.connect() as conn:
        stored = get_memory(conn, memory.id)
        assert get_current_memory(conn, memory.id) is None
    assert stored is not None
    assert stored.expires_at is not None


def test_expiry_at_query_time_is_already_inactive(services):
    with services.database.connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM (SELECT NULL AS superseded_by,"
            " strftime('%Y-%m-%dT%H:%M:%fZ', 'now') AS expires_at) m WHERE "
            + current_memory_sql("m")
        ).fetchone()
    assert row is None


@pytest.mark.asyncio
async def test_memory_forget_rejects_stale_token_and_wrong_workspace(services):
    memory = _seed(services)
    tool = MemoryForgetTool(services)
    preview = await tool.execute(id=memory.id)
    token = preview.split("confirm_token=", 1)[1].strip()
    with services.database.connect() as conn:
        conn.execute(
            "UPDATE memories SET updated_at = ? WHERE id = ?",
            ("2099-01-01T00:00:00+00:00", memory.id),
        )
    rejected = await tool.execute(id=memory.id, confirm_token=token)
    assert "拒绝遗忘" in rejected

    other = MemoryForgetTool(
        MemoryServices(workspace_id="other", database=services.database)
    )
    assert "找不到" in await other.execute(id=memory.id)


@pytest.mark.asyncio
async def test_context_created_tools_write_to_project_scope(services):
    context = ToolContext(
        config=None,  # type: ignore[arg-type]
        workspace=str(services.database.workspace),
        attributes={
            "memory_services": lambda: services,
            "memory_workspace_ids": lambda _session: ("default", "project-ws"),
        },
    )
    tool = MemoryRememberTool.create(context)
    with request_context(
        RequestContext(channel="test", chat_id="chat", session_key="session")
    ):
        result = await tool.execute(
            content="项目使用 uv 管理依赖",
            type="fact",
            tags=["python"],
            entities=["uv"],
        )
    assert "已记住" in result
    with services.database.connect() as conn:
        rows = conn.execute(
            "SELECT workspace_id, tags, metadata FROM memories"
        ).fetchall()
    assert rows[0][0] == "project-ws"
    assert "python" in rows[0][1]
    assert "uv" in rows[0][2]


def test_memory_admin_registers_new_names_and_legacy_aliases(services):
    context = ToolContext(
        config=None,  # type: ignore[arg-type]
        workspace=str(services.database.workspace),
        attributes={
            "memory_services": services,
            "runtime_memory_database": services.database,
            "memory_write_enabled": lambda: True,
            "retrieval_engine": object(),
        },
    )
    tools = {}
    for cls in ToolLoader().discover():
        if cls.__module__.rsplit(".", 1)[-1] in {"memory_admin", "memory_graph", "memory_search"} and cls.enabled(context):
            tool = cls.create(context)
            tools[tool.name] = tool
    assert isinstance(tools["add_memory"], AddMemoryTool)
    assert isinstance(tools["memory_delete"], MemoryDeleteTool)
    assert isinstance(tools["memory_space_remember"], MemoryRememberTool)
    assert isinstance(tools["memory_space_forget"], MemoryForgetTool)
    assert {"memory_space_recall", "memory_space_related", "memory_space_link"} <= tools.keys()
    assert "memory_search" not in tools


@pytest.mark.asyncio
async def test_remember_attaches_written_then_unchanged_receipt(services):
    tool = MemoryRememberTool(services)
    first = await tool.execute(content="用户偏好简洁回复", type="preference")
    second = await tool.execute(content="用户偏好简洁回复", type="preference")
    assert first.receipt["layer"] == "semantic"
    assert first.receipt["status"] == "written"
    assert first.receipt["summary"] == "用户偏好简洁回复"
    assert second.receipt["status"] == "unchanged"


@pytest.mark.asyncio
async def test_forget_preview_and_apply_receipts(services):
    memory = _seed(services)
    tool = MemoryForgetTool(services)
    preview = await tool.execute(id=memory.id)
    assert preview.receipt["status"] == "skipped"
    token = preview.split("confirm_token=", 1)[1].strip()
    result = await tool.execute(id=memory.id, confirm_token=token)
    assert result.receipt["status"] == "written"
    assert result.receipt["memory_id"] == memory.id


@pytest.mark.asyncio
async def test_delete_preview_and_apply_receipts(services):
    memory = _seed(services)
    tool = MemoryDeleteTool(services)
    preview = await tool.execute(query="uv", dry_run=True)
    assert preview.receipt["status"] == "skipped"
    assert preview.receipt["action"] == "remove"
    token = preview.split("confirm_token=", 1)[1].strip().splitlines()[0].strip()
    result = await tool.execute(query="uv", dry_run=False, confirm_token=token)
    assert result.receipt["status"] == "written"
    assert "1" in result.receipt["summary"]
    with services.database.connect() as conn:
        assert get_memory(conn, memory.id) is None


@pytest.mark.asyncio
async def test_failed_write_attaches_failed_receipt(services):
    tool = MemoryRememberTool(services)
    result = await tool.execute(content="", type="preference")
    assert result.is_error
    assert result.receipt["status"] == "failed"
    assert result.receipt["layer"] == "semantic"
