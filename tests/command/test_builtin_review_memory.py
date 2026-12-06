from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from threadkeep.bus.events import InboundMessage
from threadkeep.command.builtin import (
    builtin_command_palette,
    builtin_command_starts_agent_turn,
    cmd_review_memory,
)
from threadkeep.command.router import CommandContext
from threadkeep.webui.memory_api import create_memory
from threadkeep.webui.memory_services import MemoryServices


def _make_ctx(tmp_path: Path, services: MemoryServices, *, raw="/审查记忆", args="") -> CommandContext:
    from types import SimpleNamespace

    msg = InboundMessage(channel="cli", sender_id="u1", chat_id="direct", content=raw)
    loop = SimpleNamespace(_memory_services_for_tools=lambda: services)
    return CommandContext(msg=msg, session=None, key=msg.session_key, raw=raw, args=args, loop=loop)


def _services(tmp_path: Path) -> MemoryServices:
    return MemoryServices.for_workspace("default", tmp_path / "ws")


def test_review_memory_command_is_registered() -> None:
    palette = {c["command"] for c in builtin_command_palette()}
    assert "/审查记忆" in palette
    # side-channel: 不应开启 agent turn
    assert builtin_command_starts_agent_turn("/审查记忆") is False


@pytest.mark.asyncio
async def test_review_memory_readonly_reports_due(tmp_path) -> None:
    services = _services(tmp_path)
    row = create_memory(services, content="偏好用 uv 管理依赖", type="preference")
    mid = row["memory"]["id"]
    past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with services.database.connect() as conn:
        conn.execute("UPDATE memories SET review_after=? WHERE id=?", (past, mid))

    ctx = _make_ctx(tmp_path, services, raw="/审查记忆", args="")
    out = await cmd_review_memory(ctx)
    assert "记忆审查" in out.content
    assert "到期待复核 1" in out.content
    assert "偏好用 uv 管理依赖" in out.content
    assert "/审查记忆 同意" in out.content  # 提示如何批量复核

    # 只读不改
    with services.database.connect() as conn:
        before = conn.execute("SELECT review_after FROM memories WHERE id=?", (mid,)).fetchone()[0]
    assert before == past


@pytest.mark.asyncio
async def test_review_memory_apply_marks_reviewed(tmp_path) -> None:
    services = _services(tmp_path)
    row = create_memory(services, content="合并前必须跑 ruff", type="fact")
    mid = row["memory"]["id"]
    past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with services.database.connect() as conn:
        conn.execute("UPDATE memories SET review_after=? WHERE id=?", (past, mid))

    ctx = _make_ctx(tmp_path, services, raw="/审查记忆 同意", args="同意")
    out = await cmd_review_memory(ctx)
    assert "已复核 1 条" in out.content

    with services.database.connect() as conn:
        after = conn.execute("SELECT review_after, last_reviewed_at FROM memories WHERE id=?", (mid,)).fetchone()
    assert after["review_after"] != past
    assert after["last_reviewed_at"] is not None


@pytest.mark.asyncio
async def test_review_memory_without_services(tmp_path) -> None:
    from types import SimpleNamespace

    msg = InboundMessage(channel="cli", sender_id="u1", chat_id="direct", content="/审查记忆")
    loop = SimpleNamespace(_memory_services_for_tools=lambda: None)
    ctx = CommandContext(msg=msg, session=None, key=msg.session_key, raw="/审查记忆", args="", loop=loop)
    out = await cmd_review_memory(ctx)
    assert "记忆服务不可用" in out.content
