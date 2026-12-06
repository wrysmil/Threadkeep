"""Runtime-memory capacity errors survive the WebSocket response boundary."""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

from threadkeep.bus.queue import MessageBus
from threadkeep.channels.websocket.runtime import WebSocketChannel, WebSocketConfig
from threadkeep.channels.websocket.tests.ws_test_client import WsTestClient, http_get
from threadkeep.webui.gateway_services import build_gateway_services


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
    return frame


async def test_profile_capacity_error_keeps_status_code_and_message(tmp_path, monkeypatch):
    monkeypatch.setattr("threadkeep.config.paths.get_data_dir", lambda: tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    bus = MessageBus()
    ws_config = WebSocketConfig(host="127.0.0.1", port=0, streaming=False)
    gateway = build_gateway_services(
        config=ws_config,
        bus=bus,
        session_manager=None,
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
        boot = (
            await http_get(f"http://127.0.0.1:{port}/webui/bootstrap")
        ).json()

        async with WsTestClient(
            f"ws://127.0.0.1:{port}/", token=boot["token"]
        ) as client:
            await client.recv_ready()
            first = await _mutate(
                client,
                "memory.runtime_upsert",
                {
                    "target": "user",
                    "act": "add",
                    "content": "existing-" + "p" * 4080,
                },
            )
            assert first["event"] == "webui_response" and first["ok"] is True, first

            overflow = await _mutate(
                client,
                "memory.runtime_upsert",
                {
                    "target": "user",
                    "act": "add",
                    "content": "different-overflow",
                },
            )
            assert overflow["event"] == "webui_response"
            assert overflow["ok"] is False
            assert overflow["error"]["status"] == 409
            assert overflow["error"]["code"] == "RUNTIME_MEMORY_CAPACITY_EXCEEDED"
            assert "容量" in overflow["error"]["message"]
    finally:
        await channel.stop()
        await server
