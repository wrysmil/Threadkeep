"""Session workbench: persisted plans, scoped memory and safe read projection."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import quote
from uuid import uuid4

import pytest
from websockets.datastructures import Headers
from websockets.http11 import Request

from threadkeep.agent.tools.context import RequestContext, ToolContext, request_context
from threadkeep.agent.tools.loader import ToolLoader
from threadkeep.config.schema import ToolsConfig
from threadkeep.session.manager import SessionManager


def plan_tool(manager):
    from threadkeep.agent.tools.update_plan import UpdatePlanTool

    return UpdatePlanTool(manager)


@pytest.mark.asyncio
async def test_plan_persists_only_current_session_and_does_not_authorize_goal(tmp_path):
    manager = SessionManager(tmp_path)
    tool = plan_tool(manager)
    ctx = RequestContext(channel="websocket", chat_id="a", session_key="websocket:a")
    with request_context(ctx):
        result = await tool.execute(steps=[{"title": "检查布局", "status": "in_progress"}])
    assert not getattr(result, "is_error", False)
    persisted = SessionManager(tmp_path).read_session_snapshot("websocket:a")
    assert persisted is not None
    assert persisted.metadata["workbench_plan"]["steps"][0]["title"] == "检查布局"
    assert "goal_state" not in persisted.metadata
    assert manager.read_session_snapshot("websocket:b") is None
    previous_id = persisted.metadata["workbench_plan"]["steps"][0]["id"]
    with request_context(ctx):
        await tool.execute(steps=[{"title": "检查布局", "status": "completed"}])
    assert manager.get_or_create(ctx.session_key).metadata["workbench_plan"]["steps"][0]["id"] == previous_id


@pytest.mark.asyncio
async def test_plan_requires_context_validates_and_rolls_back_failed_save(tmp_path, monkeypatch):
    manager = SessionManager(tmp_path)
    tool = plan_tool(manager)
    assert getattr(await tool.execute(steps=[]), "is_error", False)
    session = manager.get_or_create("websocket:a")
    session.metadata["workbench_plan"] = {"steps": [], "explanation": "old"}
    manager.save(session)
    ctx = RequestContext(channel="websocket", chat_id="a", session_key=session.key)
    with request_context(ctx):
        assert getattr(await tool.execute(steps=[{"title": " ", "status": "completed"}]), "is_error", False)
        assert getattr(await tool.execute(steps=[{"title": "x", "status": "done"}]), "is_error", False)
        assert getattr(await tool.execute(steps=[{"title": "x", "status": "pending"}] * 51), "is_error", False)
        monkeypatch.setattr(manager, "save", MagicMock(side_effect=OSError("private path")))
        failed = await tool.execute(steps=[{"title": "new", "status": "pending"}])
    assert getattr(failed, "is_error", False)
    assert "private path" not in str(failed)
    assert session.metadata["workbench_plan"] == {"steps": [], "explanation": "old"}


def test_plan_auto_discovery_and_construction(tmp_path):
    manager = SessionManager(tmp_path)
    candidates = [cls for cls in ToolLoader().discover() if getattr(cls, "name", None) == "update_plan"]
    assert len(candidates) == 1
    context = ToolContext(config=ToolsConfig(), workspace=str(tmp_path), sessions=manager)
    assert candidates[0].enabled(context)
    assert candidates[0].create(context).name == "update_plan"


@pytest.mark.asyncio
async def test_plan_read_after_reload_does_not_write_or_clear(tmp_path, monkeypatch):
    manager = SessionManager(tmp_path)
    ctx = RequestContext(channel="websocket", chat_id="a", session_key="websocket:a")
    with request_context(ctx):
        await plan_tool(manager).execute(steps=[{"title": "压缩后继续", "status": "pending"}])
    reloaded = SessionManager(tmp_path)
    save = MagicMock(side_effect=AssertionError("read must not write"))
    monkeypatch.setattr(reloaded, "save", save)
    with request_context(ctx):
        result = await plan_tool(reloaded).execute()
    assert "压缩后继续" in str(result)
    assert "pending" in str(result)
    save.assert_not_called()


def test_workbench_projects_current_session_memory_and_capabilities(tmp_path):
    from threadkeep.webui.session_workbench import session_workbench_payload

    manager = SessionManager(tmp_path)
    session = manager.get_or_create("websocket:a")
    session.metadata["workbench_plan"] = {
        "steps": [{"id": "s1", "title": "修复", "status": "completed"}],
        "explanation": "先修复后验收", "updated_at": "now",
    }
    session.messages = [{"role": "assistant", "tool_calls": [
        {"function": {"name": "mcp_file_server_read", "arguments": "{}"}},
        {"id": "read-skill", "function": {"name": "read_file", "arguments": json.dumps({"path": "skills/design/SKILL.md"})}},
    ]}, {"role": "tool", "tool_call_id": "read-skill", "content": "# Design skill"}]
    memory = SimpleNamespace(
        fetch_scratchpad=MagicMock(return_value={"scratchpad": {"current_focus": "修布局", "content": "工作上下文", "updated_at": "now"}}),
        list_episodes=MagicMock(return_value={"items": [{"id": "ep", "linked_memory_ids": ["m1"]}]}),
        list_memories_by_session=MagicMock(return_value={"items": [
            {"id": "m1", "content": "偏好简洁", "updated_at": "now"},
        ]}),
    )
    executions = SimpleNamespace(list_executions=MagicMock(return_value={"executions": [
        {"invocationId": "inv", "agentName": "设计", "status": "running", "lastAction": "检查布局"}
    ]}))
    result = session_workbench_payload(session, memory_operations=memory,
        execution_operations=executions,
        skills=[{"name": "design", "source": "workspace", "enabled": True, "available": True}],
        always_skills=[], mcp_status={"file_server": "connected"})
    assert result["tasks"][0]["source"] == "plan"
    assert result["plan"]["steps"] == result["tasks"]
    assert [m["kind"] for m in result["memories"]] == ["long_term"]
    assert all(m["persisted"] for m in result["memories"])
    memory.fetch_scratchpad.assert_not_called()
    memory.list_episodes.assert_not_called()
    memory.list_memories_by_session.assert_called_once_with(
        session_id=session.key, limit=20, workspace_ids=("default",),
    )
    executions.list_executions.assert_called_once_with(chat_id="a", limit=20)
    assert result["agents"][0]["invocation_id"] == "inv"
    assert result["skills"][0]["status"] == "used"
    assert result["mcp"] == [{"name": "file_server", "status": "connected", "calls": 1, "successes": None, "failures": None}]
    assert "arguments" not in json.dumps(result)


def test_workbench_projects_knowledge_retrieval_and_sources(tmp_path):
    from threadkeep.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    search_result = (
        '<knowledge_results mode="hybrid" reason="">'
        '<result rank="1" score="0.912" chunk="chunk://c1" doc="doc://d1" kb="发布手册"'
        ' title="青鸾发布手册" heading="生产回滚流程" page="3" chars="120">'
        "<content>回滚三步</content></result>"
        '<result rank="2" score="0.700" chunk="chunk://c2" doc="doc://d1" kb="发布手册"'
        ' title="青鸾发布手册" heading="备份策略" page="" chars="80">'
        "<content>备份</content></result></knowledge_results>"
    )
    session.messages = [
        {"role": "assistant", "tool_calls": [{"id": "k1", "function": {
            "name": "knowledge_search", "arguments": json.dumps({"query": "回滚流程"})}}]},
        {"role": "tool", "tool_call_id": "k1", "content": search_result},
        {"role": "assistant", "tool_calls": [{"id": "k2", "function": {
            "name": "knowledge_search", "arguments": json.dumps({"query": "备份策略"})}}]},
        {"role": "tool", "tool_call_id": "k2", "content": (
            '<knowledge_results mode="hybrid" reason="no_candidates"><notice>没有检索到相关内容</notice>'
            "</knowledge_results>"
        )},
        {"role": "assistant", "tool_calls": [{"id": "k3", "function": {
            "name": "knowledge_read", "arguments": json.dumps({"handle": "chunk://c1"})}}]},
        {"role": "tool", "tool_call_id": "k3", "content": "<document>原文</document>"},
    ]
    knowledge = session_workbench_payload(session)["knowledge"]
    assert knowledge["calls"] == 2
    assert knowledge["reads"] == 1
    assert knowledge["empty"] == 1
    assert knowledge["failed"] == 0
    assert knowledge["queries"] == ["回滚流程", "备份策略"]
    assert [source["chunk_id"] for source in knowledge["sources"]] == ["chunk://c1", "chunk://c2"]
    assert knowledge["sources"][0] == {
        "doc_id": "doc://d1", "chunk_id": "chunk://c1", "title": "青鸾发布手册",
        "kb": "发布手册", "heading": "生产回滚流程", "page": "3", "score": "0.912",
    }
    assert knowledge["sources"][1]["page"] is None
    assert "arguments" not in json.dumps(knowledge)


def test_workbench_knowledge_deduplicates_and_counts_failures(tmp_path):
    from threadkeep.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    hit = ('<knowledge_results reason=""><result rank="1" score="0.9" chunk="chunk://c1"'
           ' doc="doc://d1" kb="库" title="文档" heading="" page="" chars="10">'
           "<content>x</content></result></knowledge_results>")
    session.messages = [
        {"role": "assistant", "tool_calls": [{"id": "k1", "function": {
            "name": "knowledge_search", "arguments": json.dumps({"query": "问题"})}}]},
        {"role": "tool", "tool_call_id": "k1", "content": hit},
        {"role": "assistant", "tool_calls": [{"id": "k2", "function": {
            "name": "knowledge_search", "arguments": json.dumps({"query": "问题"})}}]},
        {"role": "tool", "tool_call_id": "k2", "content": hit},
        {"role": "assistant", "tool_calls": [{"id": "k3", "function": {
            "name": "knowledge_search", "arguments": json.dumps({"query": "失败"})}}]},
        {"role": "tool", "tool_call_id": "k3", "content": "检索失败，没有执行检索", "is_error": True},
    ]
    knowledge = session_workbench_payload(session)["knowledge"]
    assert knowledge["calls"] == 3
    assert knowledge["failed"] == 1
    assert knowledge["queries"] == ["问题", "失败"]
    assert [source["chunk_id"] for source in knowledge["sources"]] == ["chunk://c1"]


def test_workbench_unavailable_memory_is_explicit_and_bounded(tmp_path):
    from threadkeep.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    session.metadata["goal_state"] = {"objective": "目标", "status": "completed"}
    memory = SimpleNamespace(
        list_memories_by_session=MagicMock(side_effect=RuntimeError("secret")),
    )
    result = session_workbench_payload(session, memory_operations=memory)
    assert result["goal"]["status"] == "completed"
    assert result["tasks"][0]["status"] == "completed"
    assert result["limitations"]
    assert "secret" not in json.dumps(result)


@pytest.mark.parametrize("project_scoped", [False, True])
def test_workbench_memory_items_carry_workspace(tmp_path, project_scoped):
    from functools import partial

    from threadkeep.memory.models import Memory
    from threadkeep.memory.provenance import session_memory_workspace_id
    from threadkeep.memory.repository import add_memory
    from threadkeep.webui import memory_api
    from threadkeep.webui.memory_services import MemoryServices
    from threadkeep.webui.session_workbench import session_workbench_payload

    services = MemoryServices.for_workspace("default", tmp_path)
    session = SessionManager(tmp_path).get_or_create("websocket:a")
    if project_scoped:
        session.metadata["workspace_scope"] = {"project_path": str(tmp_path)}
    workspace_id = session_memory_workspace_id(session)
    with services.database.connect() as conn:
        for key in ("a", "b"):
            add_memory(conn, Memory(id="memory-" + key, content="memory " + key,
                                   created_at="now", workspace_id=workspace_id,
                                   metadata={"provenance": {"session_id": "websocket:" + key}}))
    operations = SimpleNamespace(
        list_memories_by_session=partial(memory_api.list_memories_by_session_payload, services),
    )
    result = session_workbench_payload(session, memory_operations=operations)
    assert [row["content"] for row in result["memories"]] == ["memory a"]
    assert "memory b" not in json.dumps(result)
    assert result["memories"][0]["workspace_id"] == workspace_id
    assert result["memories"][0]["is_global"] is (workspace_id == "default")


def test_workbench_lists_memories_extracted_from_current_session(tmp_path):
    """抽取产出、但 episode 没有关联的记忆也必须出现在工作台。

    现实里 ``episode.linked_memory_ids`` 常为空（模型不填 subject），
    工作台必须按 ``provenance.session_id`` 反查，否则恒显示「No memories linked」。
    """
    from functools import partial

    from threadkeep.memory.models import Memory
    from threadkeep.memory.repository import add_memory
    from threadkeep.webui import memory_api
    from threadkeep.webui.memory_services import MemoryServices
    from threadkeep.webui.session_workbench import session_workbench_payload

    services = MemoryServices.for_workspace("default", tmp_path)
    with services.database.connect() as conn:
        add_memory(conn, Memory(
            id="m-mine", content="本会话抽出的约定", created_at="now",
            workspace_id="default",
            metadata={"provenance": {"session_id": "websocket:a"}},
        ))
        add_memory(conn, Memory(
            id="m-other-session", content="别的会话的记忆", created_at="now",
            workspace_id="default",
            metadata={"provenance": {"session_id": "websocket:b"}},
        ))
        add_memory(conn, Memory(
            id="m-other-workspace", content="别的工作区的记忆", created_at="now",
            workspace_id="ws-x",
            metadata={"provenance": {"session_id": "websocket:a"}},
        ))
    operations = SimpleNamespace(
        fetch_scratchpad=partial(memory_api.scratchpad_payload, services),
        list_episodes=partial(memory_api.list_episodes_payload, services),
        fetch_memory=partial(memory_api.fetch_memory_payload, services),
        list_memories_by_session=partial(
            memory_api.list_memories_by_session_payload, services
        ),
    )
    session = SessionManager(tmp_path).get_or_create("websocket:a")

    result = session_workbench_payload(session, memory_operations=operations)

    long_term = [row for row in result["memories"] if row["kind"] == "long_term"]
    assert [row["content"] for row in long_term] == ["本会话抽出的约定"]
    assert {row["source"] for row in long_term} == {"session:websocket:a"}
    assert long_term[0]["workspace_id"] == "default"
    assert long_term[0]["is_global"] is True
    rendered = json.dumps(result, ensure_ascii=False)
    assert "别的会话的记忆" not in rendered
    assert "别的工作区的记忆" not in rendered


def test_projection_bounds_historical_records_and_content(tmp_path):
    from threadkeep.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    session.metadata["workbench_plan"] = {"steps": [
        {"id": str(i), "title": "x" * 1000, "status": "pending"} for i in range(100)
    ]}
    memory = SimpleNamespace(
        list_memories_by_session=lambda **_: {
            "items": [{"id": str(i), "content": "y" * 10000} for i in range(100)],
        },
    )
    result = session_workbench_payload(session, memory_operations=memory)
    assert len(result["tasks"]) == 50
    assert all(len(row["title"]) <= 300 for row in result["tasks"])
    assert len(result["memories"]) == 20
    assert all(len(row["content"]) <= 4000 for row in result["memories"])


def test_mcp_calls_use_real_sanitized_server_prefix(tmp_path):
    from threadkeep.agent.tools.mcp import _sanitize_mcp_tool_name
    from threadkeep.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    name = "file.server 中文"
    session.messages = [{"role": "assistant", "tool_calls": [
        {"function": {"name": _sanitize_mcp_tool_name(f"mcp_{name}_read")}}
    ]}]
    result = session_workbench_payload(session, mcp_status={name: "configured"})
    assert result["mcp"] == [{"name": name, "status": "configured", "calls": 1,
                              "successes": None, "failures": None}]


@pytest.mark.asyncio
async def test_workbench_get_auth_namespace_missing_and_real_persisted_plan(tmp_path):
    from threadkeep.webui.ws_http import GatewayHTTPHandler

    manager = SessionManager(tmp_path)
    session = manager.get_or_create("websocket:a")
    manager.save(session)
    with request_context(RequestContext(channel="websocket", chat_id="a", session_key=session.key)):
        await plan_tool(manager).execute(steps=[{"title": "真实计划", "status": "pending"}])
    handler = GatewayHTTPHandler.__new__(GatewayHTTPHandler)
    handler.session_manager = manager
    handler.check_api_token = lambda request: request.headers.get("Authorization") == "Bearer tok"
    handler.memory_operations = None
    handler.subagent_execution_operations = None
    handler._mcp_runtime_status = None
    handler.skills_workspace_path = tmp_path
    handler.disabled_skills = set()
    handler.settings = SimpleNamespace(config=SimpleNamespace(load=lambda: SimpleNamespace(
        tools=SimpleNamespace(mcp_servers={})
    )))
    for key, token, status in [(session.key, "bad", 401), ("telegram:a", "tok", 404), ("websocket:missing", "tok", 404), (session.key, "tok", 200)]:
        encoded = quote(key, safe="")
        request = Request(f"/api/sessions/{encoded}/workbench", Headers([("Authorization", f"Bearer {token}")]))
        response = await handler._dispatch_session_routes(request, request.path)
        assert response.status_code == status
        if status == 200:
            assert json.loads(response.body)["tasks"][0]["title"] == "真实计划"


def test_workbench_projects_runtime_memory_for_session_scope(tmp_path):
    from threadkeep.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    memory = SimpleNamespace(
        list_memories_by_session=MagicMock(return_value={"items": []}),
        runtime_memory_for_session=MagicMock(return_value={
            "profile": [{"id": "u1", "content": "回复先给结论", "importance": "critical",
                         "workspace_id": "default", "branches": [], "updated_at": "now"}],
            "rules": [{"id": "r1", "content": "合并前跑回归", "importance": "normal",
                       "workspace_id": "default", "branches": ["main"], "updated_at": "now"}],
        }),
    )
    result = session_workbench_payload(session, memory_operations=memory)
    runtime_items = [row for row in result["memories"] if row["kind"] == "working"]
    assert [row["source"] for row in runtime_items] == [
        "runtime_memory:user", "runtime_memory:memory",
    ]
    assert runtime_items[0]["importance"] == "critical"
    assert runtime_items[1]["branches"] == ["main"]
    assert all(row["persisted"] for row in runtime_items)
    memory.runtime_memory_for_session.assert_called_once_with(
        workspace_ids=("default",), branch=None, limit=20,
    )


def test_workbench_runtime_memory_unavailable_is_reported(tmp_path):
    from threadkeep.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    memory = SimpleNamespace(list_memories_by_session=MagicMock(return_value={"items": []}))
    result = session_workbench_payload(session, memory_operations=memory)
    assert result["memories"] == []
    assert "runtime_memory_unavailable" in result["limitations"]


def test_workbench_reports_truncated_runtime_memory(tmp_path):
    from threadkeep.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    memory = SimpleNamespace(
        list_memories_by_session=MagicMock(return_value={"items": []}),
        runtime_memory_for_session=MagicMock(return_value={
            "profile": [
                {"id": f"u{index}", "content": f"画像 {index}", "importance": "normal",
                 "workspace_id": "default", "branches": [], "updated_at": "now"}
                for index in range(20)
            ],
            "rules": [],
            "counts": {"profile": 25, "rules": 3},
        }),
    )
    result = session_workbench_payload(session, memory_operations=memory)
    assert result["runtime_memory_truncated"] == 8


def test_git_branch_probe_is_cached(monkeypatch):
    from threadkeep.webui import session_workbench

    calls = []

    def fake_run(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="main\n")

    monkeypatch.setattr("subprocess.run", fake_run)
    path = f"/tmp/branch-cache-{uuid4().hex}"
    assert session_workbench._git_branch(path) == "main"
    assert session_workbench._git_branch(path) == "main"
    assert len(calls) == 1
