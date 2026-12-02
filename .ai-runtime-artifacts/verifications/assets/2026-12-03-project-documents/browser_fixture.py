"""Start a disposable real WebUI/Gateway fixture for Chrome smoke tests.

Usage from the repository root::

  python .ai-runtime-artifacts/verifications/assets/2026-12-03-project-documents/browser_fixture.py \
    --dist /tmp/zhixu-web-build.<id>/dist

The fixture prints ``BROWSER_URL=...`` and remains alive until SIGINT. It never
loads the user's normal config or sidebar state.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import socket
import tempfile
from pathlib import Path

from nanobot.bus.queue import MessageBus
from nanobot.channels.websocket.runtime import WebSocketChannel, WebSocketConfig
from nanobot.config.loader import set_config_path
from nanobot.memory.project_document_scopes import strict_workspace_id
from nanobot.webui.gateway_services import build_gateway_services
from nanobot.webui.sidebar_state import write_webui_sidebar_state
from nanobot.workspace_identity import reset_workspace_identity_cache, workspace_identity_id


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def run(dist: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="zhixu-project-documents-") as raw_root:
        root = Path(raw_root)
        config_path = root / "config.json"
        config_path.write_text(json.dumps({"channels": {"websocket": {}}}), encoding="utf-8")
        set_config_path(config_path)
        reset_workspace_identity_cache()
        project_a = root / "project-a"
        project_b = root / "project-b"
        project_a.mkdir()
        project_b.mkdir()
        id_a = workspace_identity_id(project_a)
        id_b = workspace_identity_id(project_b)
        assert strict_workspace_id(project_a) == id_a
        assert strict_workspace_id(project_b) == id_b
        write_webui_sidebar_state(
            {
                "project_entries": [
                    {"key": "a", "path": str(project_a), "name": "Project A"},
                    {"key": "b", "path": str(project_b), "name": "Project B"},
                ]
            }
        )
        port = _free_port()
        secret = secrets.token_urlsafe(24)
        config = WebSocketConfig(
            host="127.0.0.1",
            port=port,
            token=secret,
            token_issue_path="/webui/token",
            token_issue_secret=secret,
            websocket_requires_token=True,
            allow_from=["*"],
        )
        bus = MessageBus()
        gateway = build_gateway_services(
            config=config,
            bus=bus,
            session_manager=None,
            static_dist_path=dist,
            workspace_path=root,
            default_restrict_to_workspace=False,
            config_path=config_path,
            runtime_model_name=lambda: None,
            runtime_surface="browser",
            runtime_capabilities_overrides=None,
        )
        channel = WebSocketChannel(config, bus, gateway=gateway)
        task = asyncio.create_task(channel.start())
        try:
            for _ in range(100):
                if channel._running:
                    break
                await asyncio.sleep(0.05)
            if not channel._running:
                raise RuntimeError("gateway websocket listener did not start")
            print(f"BROWSER_URL=http://127.0.0.1:{port}/#/memory?bootstrapSecret={secret}", flush=True)
            print(f"PROJECT_A={id_a}", flush=True)
            print(f"PROJECT_B={id_b}", flush=True)
            await asyncio.Event().wait()
        finally:
            await channel.stop()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.dist.resolve()))


if __name__ == "__main__":
    main()
