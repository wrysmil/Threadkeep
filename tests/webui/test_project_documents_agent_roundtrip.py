"""Project documents through a real gateway socket and model tool rounds."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from threadkeep.agent.loop import AgentLoop
from threadkeep.bus.events import InboundMessage
from threadkeep.bus.queue import MessageBus
from threadkeep.channels.websocket.runtime import WebSocketChannel, WebSocketConfig
from threadkeep.channels.websocket.tests.ws_test_client import WsTestClient, http_get
from threadkeep.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from threadkeep.webui.gateway_services import build_gateway_services
from threadkeep.webui.sidebar_state import write_webui_sidebar_state

_BASE = "/api/settings/memory/project-documents"


def _tool_call(name, arguments):
    return LLMResponse(
        content=None,
        tool_calls=[ToolCallRequest(id=uuid4().hex, name=name, arguments=arguments)],
    )


async def _mutate(client, action, payload):
    request_id = uuid4().hex
    await client.ws.send(
        json.dumps(
            {
                "type": "webui_request",
                "request_id": request_id,
                "action": action,
                "payload": payload,
            }
        )
    )
    async with asyncio.timeout(5):
        while (frame := await client.recv_raw()).get("request_id") != request_id:
            continue
    assert frame["event"] == "webui_response" and frame["ok"] is True
    return frame["result"]


async def test_project_documents_roundtrip_through_gateway_and_agent(tmp_path, monkeypatch):
    monkeypatch.setattr("threadkeep.config.paths.get_data_dir", lambda: tmp_path)
    project_a = tmp_path / "project-a"
    project_b = tmp_path / "project-b"
    workspace = tmp_path / "workspace"
    project_a.mkdir()
    project_b.mkdir()
    workspace.mkdir()
    write_webui_sidebar_state(
        {
            "project_entries": [
                {"path": str(project_a), "name": "Project A"},
                {"path": str(project_b), "name": "Project B"},
                {"path": str(workspace), "name": "Registered host workspace"},
            ]
        }
    )

    provider = MagicMock(spec=LLMProvider)
    provider.get_default_model.return_value = "test-model"
    provider.generation = SimpleNamespace(max_tokens=4096, temperature=0.1, reasoning_effort=None)
    provider.estimate_prompt_tokens = MagicMock(return_value=(1000, "test"))
    provider.can_resume_conversation_state.return_value = False
    provider.chat_with_retry = AsyncMock(
        side_effect=[
            _tool_call("document_search", {"query": "网关"}),
            _tool_call(
                "document_manage",
                {
                    "action": "create",
                    "title": "Agent 部署文档",
                    "content": "Agent 记录的部署步骤\n",
                },
            ),
            LLMResponse(content="done", tool_calls=[]),
            _tool_call("document_search", {"query": "网关"}),
            LLMResponse(content="done", tool_calls=[]),
            LLMResponse(content="disabled", tool_calls=[]),
            LLMResponse(content="invalid scope", tool_calls=[]),
            LLMResponse(content="enabled again", tool_calls=[]),
        ]
    )
    bus = MessageBus()
    memory_enabled = True
    loop = AgentLoop(bus=bus, provider=provider, workspace=workspace, model="test-model",
                     memory_enabled_provider=lambda: memory_enabled)
    ws_config = WebSocketConfig(host="127.0.0.1", port=0, streaming=False)
    gateway = build_gateway_services(
        config=ws_config,
        bus=bus,
        session_manager=loop.sessions,
        static_dist_path=None,
        workspace_path=workspace,
        default_restrict_to_workspace=False,
        config_path=tmp_path / "config.json",
        runtime_model_name=lambda: "test-model",
        runtime_surface="browser",
        runtime_capabilities_overrides=None,
    )
    channel = WebSocketChannel(ws_config, bus, gateway=gateway)
    server = asyncio.create_task(channel.start())
    try:
        async with asyncio.timeout(5):
            while channel._server is None:
                await asyncio.sleep(0.01)
        port = channel._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        boot = (await http_get(f"{base}/webui/bootstrap")).json()
        headers = {"Authorization": f"Bearer {boot['api_token']}"}
        workspaces = (await http_get(f"{base}{_BASE}/workspaces", headers)).json()["items"]
        ids = {entry["name"]: entry["id"] for entry in workspaces}
        project_a_id = ids["Project A"]

        assert (await http_get(f"{base}{_BASE}/workspaces")).status_code == 401
        assert (await http_get(f"{base}{_BASE}/create", headers)).status_code == 405
        assert (await http_get(f"{base}{_BASE}/delete", headers)).status_code == 405
        async with WsTestClient(f"ws://127.0.0.1:{port}/", token=boot["token"]) as client:
            await client.recv_ready()
            create_payload = {
                "workspaceId": project_a_id,
                "requestId": str(uuid4()),
                "title": "WebUI 文档",
                "content": "# 部署\n\n启动网关。\n\n另一段只在详情出现。\n",
            }
            created = await _mutate(client, "memory.project_document_create", create_payload)
            assert created["ok"] and created["result"]["outcome"] == "created"
            web_id = created["result"]["document"]["id"]
            retry = await _mutate(client, "memory.project_document_create", create_payload)
            assert retry == created
            wrong_scope = await _mutate(
                client,
                "memory.project_document_archive",
                {
                    "workspaceId": ids["Project B"],
                    "id": web_id,
                    "requestId": str(uuid4()),
                    "expectedRevision": 1,
                },
            )
            assert not wrong_scope["ok"]
            assert wrong_scope["error"]["code"] == "DOCUMENT_NOT_FOUND"

            disposable = await _mutate(client, "memory.project_document_create", {
                "workspaceId": project_a_id, "requestId": str(uuid4()), "title": "临时文档",
                "content": "这份独立文档用于删除验收。",
            })
            disposable_id = disposable["result"]["document"]["id"]
            delete_payload = {
                "workspaceId": project_a_id, "id": disposable_id,
                "requestId": str(uuid4()), "expectedRevision": 1,
            }
            deleted = await _mutate(client, "memory.project_document_delete", delete_payload)
            assert deleted["ok"] and deleted["result"]["outcome"] == "deleted"
            assert deleted["result"]["usage"]["activeCount"] == 1
            assert await _mutate(client, "memory.project_document_delete", delete_payload) == deleted

        deleted_detail = await http_get(
            f"{base}{_BASE}/detail?workspaceId={project_a_id}&id={disposable_id}", headers,
        )
        assert deleted_detail.status_code == 404
        assert deleted_detail.json()["code"] == "DOCUMENT_NOT_FOUND"

        other_detail = await http_get(
            f"{base}{_BASE}/detail?workspaceId={ids['Project B']}&id={web_id}",
            headers,
        )
        assert other_detail.status_code == 404
        assert other_detail.json()["code"] == "DOCUMENT_NOT_FOUND"

        for project in (project_a, project_b):
            await loop._dispatch(
                InboundMessage(
                    channel="websocket",
                    sender_id="tester",
                    chat_id=project.name,
                    content="查阅项目文档",
                    metadata={"workspace_scope": {"project_path": str(project)}},
                )
            )

        calls = provider.chat_with_retry.await_args_list
        first_search = next(msg for msg in calls[1].kwargs["messages"] if msg.get("role") == "tool")
        assert json.loads(first_search["content"]) == {
            "items": [
                {
                    "id": web_id,
                    "title": "WebUI 文档",
                    "revision": 1,
                    "status": "active",
                    "snippet": "启动网关。",
                    "startLine": 3,
                    "endLine": 3,
                }
            ]
        }
        other_search = next(msg for msg in calls[4].kwargs["messages"] if msg.get("role") == "tool")
        assert json.loads(other_search["content"]) == {"items": []}

        for memory_enabled, project in (
            (False, project_a), (True, tmp_path / "removed-project"), (True, project_a),
        ):
            await loop._dispatch(InboundMessage(
                channel="websocket", sender_id="tester", chat_id="toggle-check",
                content="检查可用工具", metadata={"workspace_scope": {"project_path": str(project)}},
            ))
        for call, expected in zip(provider.chat_with_retry.await_args_list[-3:], (False, False, True), strict=True):
            names = {tool["function"]["name"] for tool in call.kwargs["tools"]}
            assert ("document_create" in names) is expected

        response = await http_get(f"{base}{_BASE}?workspaceId={project_a_id}", headers)
        assert response.status_code == 200
        agent_doc = next(
            doc for doc in response.json()["items"] if doc["title"] == "Agent 部署文档"
        )
        response = await http_get(
            f"{base}{_BASE}/detail?workspaceId={project_a_id}&id={agent_doc['id']}", headers
        )
        assert response.json()["document"]["content"] == "Agent 记录的部署步骤\n"
    finally:
        await channel.stop()
        await server
