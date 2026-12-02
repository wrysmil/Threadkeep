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
from uuid import uuid4

from nanobot.bus.queue import MessageBus
from nanobot.channels.websocket.runtime import WebSocketChannel, WebSocketConfig
from nanobot.config.loader import set_config_path
from nanobot.memory.project_document_scopes import registered_project_scopes, strict_workspace_id
from nanobot.memory.project_documents import ProjectDocumentService
from nanobot.webui.gateway_services import build_gateway_services
from nanobot.webui.sidebar_state import write_webui_sidebar_state
from nanobot.workspace_identity import reset_workspace_identity_cache, workspace_identity_id


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def seed_archive(root: Path, project_id: str) -> None:
    service = ProjectDocumentService(root, registered_project_scopes)
    samples = [
        ("会话上下文设计", "记录回合内记忆、当前工作区和消息历史的读取边界。", "上下文从本轮所属工作区解析。", ["docs/context.md"]),
        ("启动与排查", "说明本地网关启动、常见错误定位和日志检查方法。", "先确认本地进程与端口，再读取网关日志。", ["docs/troubleshooting.md"]),
        ("数据迁移记录", "历史版本迁移记录，保留供排查。", "迁移前保留完整备份。", ["docs/migrations.md"]),
        ("测试用例与发布验收", "说明工作区隔离、版本冲突和浏览器验证范围。", "检查项目隔离和持久化。", ["docs/acceptance.md"]),
        ("项目工作区联调手册", "介绍工作区归属、网关启动、文档检索与管理页的联调步骤，供新成员复用。",
         "管理页和 Agent 使用同一个项目文档服务。工作区从当前会话解析，正文以 Markdown 保存在本地。\n\n"
         "## 联调步骤\n\n1. 启动网关并打开记忆中心。\n2. 选择工作区，创建并预览一份文档。\n"
         "3. 在当前工作区搜索，再切换项目检查隔离。\n\n"
         "## 版本与归档\n\n更新前读取当前修订号。归档后保留正文，可从归档目录再次查阅。",
         ["docs/project-workspace.md", "nanobot/webui/gateway_services.py", "webui/src/components/settings/memory/ProjectDocumentsView.tsx"]),
    ]
    for title, description, content, paths in samples:
        created = service.create(workspace_id=project_id, request_id=str(uuid4()),
                                 title=title, description=description, content="# " + title + "\n\n" + content,
                                 source_paths=paths)["document"]
        if title == "数据迁移记录":
            service.archive(workspace_id=project_id, id=created["id"],
                            request_id=str(uuid4()), expected_revision=created["revision"])


async def run(dist: Path, *, demo: bool) -> None:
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
        entries = [
            {"key": "a", "path": str(project_a), "name": "Project A"},
            {"key": "b", "path": str(project_b), "name": "Project B"},
        ]
        if demo:
            project_demo = root / "demo"
            project_demo.mkdir()
            entries.append({"key": "demo", "path": str(project_demo), "name": "Zhixu 示例工作区"})
        write_webui_sidebar_state({"project_entries": entries})
        if demo:
            seed_archive(root, workspace_identity_id(project_demo))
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
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.dist.resolve(), demo=args.demo))


if __name__ == "__main__":
    main()
