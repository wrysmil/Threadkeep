"""Agent 项目文档工具的回合限制与写入契约。"""

import asyncio
import json

import pytest

from threadkeep.agent.tools.context import RequestContext, ToolContext, request_context
from threadkeep.agent.tools.project_documents import (
    DocumentCreateTool,
    DocumentManageTool,
    DocumentSearchTool,
    ProjectDocumentTurnState,
)
from threadkeep.agent.tools.registry import ToolRegistry


class FakeError(ValueError):
    code = "DOCUMENT_ERROR"
    details = {}


class FakeDocuments:
    def __init__(self):
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(("search", kwargs))
        return {
            "items": [
                {
                    "id": "d1",
                    "title": "网关",
                    "revision": 1,
                    "status": "active",
                    "snippet": "启动网关",
                    "startLine": 1,
                    "endLine": 1,
                }
            ]
        }

    def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        return {"outcome": "created", "document": {"id": "d2", "revision": 1}, "usage": {}}

    def update(self, **kwargs):
        self.calls.append(("update", kwargs))
        return {"outcome": "updated", "document": {"id": kwargs["id"], "revision": 2}, "usage": {}}

    def archive(self, **kwargs):
        self.calls.append(("archive", kwargs))
        return {"outcome": "archived", "document": {"id": kwargs["id"], "revision": 3}, "usage": {}}


def _tool(service=None, *, enabled=True, scope="project-a", kind="search"):
    service = service or FakeDocuments()
    cls = {
        "search": DocumentSearchTool,
        "create": DocumentCreateTool,
        "manage": DocumentManageTool,
    }[kind]
    return cls.create(
        ToolContext(
            config=object(),
            workspace="/tmp",
            attributes={
                "project_documents_service": lambda: service,
                "project_documents_scope": lambda: scope,
                "project_documents_enabled": lambda: enabled,
            },
        )
    ), service


def _ctx(turn="turn-1", workspace="project-a"):
    attrs = {"project_documents_state": ProjectDocumentTurnState(workspace)} if workspace else {}
    return RequestContext(
        channel="webui", chat_id="c1", session_key="s1", turn_id=turn, attributes=attrs
    )


async def _run(tool, *, ctx=None, **kwargs):
    with request_context(ctx or _ctx()):
        return await tool.execute(**kwargs)


@pytest.mark.asyncio
async def test_search_is_limited_to_one_per_turn():
    tool, service = _tool(kind="search")
    ctx = _ctx()
    first = await _run(tool, ctx=ctx, query="网关")
    second = await _run(tool, ctx=ctx, query="部署")
    assert not first.is_error
    assert first.receipt is None
    assert second.is_error and "SEARCH_LIMIT_REACHED" in str(second)
    assert [name for name, _ in service.calls] == ["search"]


@pytest.mark.asyncio
async def test_create_requires_a_full_project_search():
    create, service = _tool(kind="create")
    denied = await _run(create, title="规则", content="# 内容")
    assert denied.is_error and "SEARCH_REQUIRED" in str(denied)
    search, _ = _tool(service=service, kind="search")
    ctx = _ctx()
    await _run(search, ctx=ctx, query="规则")
    created = await _run(create, ctx=ctx, title="规则", content="# 内容")
    assert not created.is_error
    assert [name for name, _ in service.calls] == ["search", "create"]
    assert "auto_archive" not in service.calls[-1][1]


@pytest.mark.asyncio
async def test_update_and_archive_require_revision():
    search, service = _tool(kind="search")
    manage, _ = _tool(service=service, kind="manage")
    await _run(search, query="x")
    bad = await _run(manage, action="update", id="d1", title="x")
    assert bad.is_error and "expectedRevision" in str(bad)
    updated = await _run(manage, action="update", id="d1", expectedRevision=1, title="新")
    archived = await _run(manage, action="archive", id="d1", expectedRevision=2)
    assert not updated.is_error and not archived.is_error
    assert [name for name, _ in service.calls] == ["search", "update", "archive"]
    assert service.calls[1][1]["auto_archive"] is True
    assert "auto_archive" not in service.calls[2][1]


@pytest.mark.asyncio
async def test_managed_create_enables_capacity_maintenance_after_archived_search():
    search, service = _tool(kind="search")
    manage, _ = _tool(service=service, kind="manage")
    ctx = _ctx()
    searched = await _run(search, ctx=ctx, query="网关", includeArchived=True)
    assert not searched.is_error
    assert service.calls[0][1]["include_archived"] is True
    assert service.calls[0][1]["id"] is None
    created = await _run(manage, ctx=ctx, action="create", title="规则", content="# 内容")
    assert not created.is_error
    assert service.calls[1][1]["auto_archive"] is True


@pytest.mark.asyncio
async def test_project_and_memory_gate_are_checked_at_execution():
    tool, _ = _tool(enabled=False, kind="search")
    result = await _run(tool, query="x")
    assert result.is_error and "MEMORY_DISABLED" in str(result)
    tool, _ = _tool(kind="search")
    result = await _run(tool, ctx=_ctx(workspace=None), query="x")
    assert result.is_error and "PROJECT_REQUIRED" in str(result)


@pytest.mark.asyncio
async def test_search_result_is_json_and_does_not_include_full_document():
    tool, _ = _tool(kind="search")
    result = await _run(tool, query="x")
    payload = json.loads(str(result))
    assert "items" in payload and "content" not in payload


@pytest.mark.asyncio
async def test_registry_and_parallel_calls_share_one_main_turn_slot():
    tool, service = _tool(kind="search")
    registry = ToolRegistry()
    registry.register(tool)
    ctx = _ctx()
    with request_context(ctx):
        results = await asyncio.gather(
            registry.execute("document_search", {"query": "a"}),
            registry.execute("document_search", {"query": "b"}),
        )
    assert sum(not result.is_error for result in results) == 1
    assert [name for name, _ in service.calls] == ["search"]
    next_tool, _ = _tool(service=service, kind="search")
    with request_context(_ctx(turn="turn-2")):
        result = await next_tool.execute(query="下一轮")
    assert not result.is_error


@pytest.mark.asyncio
async def test_invalid_search_does_not_claim_slot_and_registry_rejects_extra_fields():
    tool, service = _tool(kind="search")
    ctx = _ctx()
    with request_context(ctx):
        invalid = await tool.execute(query="一 二 三 四 五 六 七 八 九")
        assert invalid.is_error and "INVALID_INPUT" in str(invalid)
        valid = await tool.execute(query="有效")
    assert not valid.is_error
    assert len(service.calls) == 1
    registry = ToolRegistry()
    registry.register(_tool(kind="manage")[0])
    with request_context(_ctx(turn="turn-3")):
        result = await registry.execute(
            "document_manage",
            {"action": "archive", "id": "d1", "expectedRevision": 1, "unexpected": True},
        )
    assert result.is_error


@pytest.mark.asyncio
async def test_create_attaches_document_receipt():
    create, service = _tool(kind="create")
    search, _ = _tool(service=service, kind="search")
    ctx = _ctx()
    await _run(search, ctx=ctx, query="网关")
    created = await _run(create, ctx=ctx, title="网关", content="# 启动网关")
    assert not created.is_error
    assert created.receipt["layer"] == "document"
    assert created.receipt["action"] == "create"
    assert created.receipt["status"] == "written"
    assert created.receipt["memory_id"] == "d2"
