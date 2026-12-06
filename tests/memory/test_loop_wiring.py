"""装配测试：会话删除观察者及真实聊天轮次的记忆写入策略。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from threadkeep.agent.hook import AgentTurnHookContext
from threadkeep.agent.loop import AgentLoop
from threadkeep.bus.queue import MessageBus
from threadkeep.memory.runtime import project_runtime_memory
from threadkeep.memory.scratchpad_writer import ScratchpadWriter
from threadkeep.providers.base import LLMProvider, LLMResponse
from threadkeep.session.manager import Session, SessionManager
from threadkeep.webui.memory_services import MemoryServices

# ---------------------------------------------------------------------------
# 测试替身与构造辅助
# ---------------------------------------------------------------------------


class _RecordingExtractor:
    """替代 MemoryExtractor：记录提取调用，不触达 LLM。"""

    def __init__(
        self,
        database: Any,
        runtime: Any,
        workspace_id: str = "default",
        user_id: str = "default",
    ) -> None:
        self.database = database
        self.runtime = runtime
        self.workspace_id = workspace_id
        self.user_id = user_id

def _make_provider(default_model: str = "test-model") -> MagicMock:
    provider = MagicMock(spec=LLMProvider)
    provider.get_default_model.return_value = default_model
    provider.generation = SimpleNamespace(max_tokens=4096, temperature=0.1, reasoning_effort=None)
    provider.estimate_prompt_tokens = MagicMock(return_value=(10_000, "test"))
    return provider


def _make_loop(tmp_path: Path, **overrides: Any) -> AgentLoop:
    kwargs: dict[str, Any] = dict(
        bus=MessageBus(),
        provider=_make_provider(),
        workspace=tmp_path,
        model="test-model",
        context_window_tokens=128_000,
    )
    kwargs.update(overrides)
    return AgentLoop(**kwargs)


def _seed_session(sm: SessionManager, key: str, text: str = "remember: run ruff") -> Session:
    session = sm.get_or_create(key)
    session.messages.append({"role": "user", "content": text})
    sm.save(session)
    return session


# ---------------------------------------------------------------------------
# SessionManager：删除观察者
# ---------------------------------------------------------------------------


def test_delete_session_observer_receives_pre_deletion_session(tmp_path: Path) -> None:
    """观察者收到删除前的 Session（含原 messages），既有单槽位观察者不受影响。"""
    sm = SessionManager(tmp_path)
    key = "websocket:abc"
    _seed_session(sm, key, "hello memory")

    deleted_keys: list[str] = []
    captured: list[Session] = []
    sm.set_delete_observer(deleted_keys.append)
    sm.set_delete_session_observer(captured.append)

    assert sm.delete_session(key) is True

    assert deleted_keys == [key]
    assert len(captured) == 1
    assert captured[0].key == key
    # 契约 §1：保存后消息带持久坐标（memory_seq），删除观察者看到的是最终形状。
    assert captured[0].messages == [
        {"role": "user", "content": "hello memory", "memory_seq": 1}
    ]


def test_delete_session_observer_absent_when_not_registered(tmp_path: Path) -> None:
    """未注册时删除照常返回，不引入任何副作用。"""
    sm = SessionManager(tmp_path)
    key = "websocket:plain"
    _seed_session(sm, key)

    assert sm._delete_session_observer is None
    assert sm.delete_session(key) is True
    assert sm.delete_session("websocket:missing") is False


async def test_delete_session_does_not_block_on_observer(tmp_path: Path) -> None:
    """观察者只派发任务；delete_session 立即返回，不等后台工作完成。"""
    sm = SessionManager(tmp_path)
    key = "websocket:slow"
    _seed_session(sm, key)

    progressed: list[str] = []

    async def _work() -> None:
        progressed.append("done")

    def _observer(session: Session) -> None:
        asyncio.get_running_loop().create_task(_work())

    sm.set_delete_session_observer(_observer)

    assert sm.delete_session(key) is True
    assert progressed == []  # 未等待后台任务
    await asyncio.sleep(0)
    assert progressed == ["done"]


def test_delete_session_survives_observer_failure(tmp_path: Path) -> None:
    """观察者抛异常时 delete_session 仍正常返回 True/False。"""
    sm = SessionManager(tmp_path)
    key = "websocket:boom"
    _seed_session(sm, key)

    def _boom(session: Session) -> None:
        raise RuntimeError("observer exploded")

    sm.set_delete_session_observer(_boom)

    assert sm.delete_session(key) is True
    assert sm.delete_session("websocket:missing") is False


def test_delete_session_skips_observer_without_cached_session(tmp_path: Path) -> None:
    """未缓存（如进程重启后直接从磁盘删除）时静默跳过观察者。"""
    sm = SessionManager(tmp_path)
    key = "websocket:ondisk"
    _seed_session(sm, key)
    sm.invalidate(key)

    captured: list[Session] = []
    sm.set_delete_session_observer(captured.append)

    assert sm.delete_session(key) is True
    assert captured == []


# ---------------------------------------------------------------------------
# AgentLoop：默认关闭零副作用
# ---------------------------------------------------------------------------


def test_memory_extraction_disabled_by_default(tmp_path: Path) -> None:
    """默认关闭：无 hook 工厂、无删除观察者、AutoCompact 无 Quick Facts 回调。"""
    loop = _make_loop(tmp_path)

    assert loop._hook_factories == []
    assert loop._memory_review is None
    assert loop.sessions._delete_session_observer is None
    assert loop.auto_compact._quick_facts_hook is None
    # 未启用抽取时 API 装配拿不到结束 flush 的 provider，端点按契约返回 503。
    assert loop.memory_extractor_provider is None


def test_memory_extraction_disabled_leaves_turn_hook_chain_clean(tmp_path: Path) -> None:
    """默认关闭时按轮工厂链不产出 MemoryExtractionHook。"""
    loop = _make_loop(tmp_path)

    created = [
        factory(AgentTurnHookContext(session_key="websocket:abc"))
        for factory in loop._hook_factories
    ]
    assert created == []


# ---------------------------------------------------------------------------
# AgentLoop：opt-in 装配
# ---------------------------------------------------------------------------


async def test_memory_review_runs_from_normal_turn_and_skips_old_background_paths(
    tmp_path: Path,
) -> None:
    services = MemoryServices.for_workspace("default", tmp_path)
    provider = _make_provider()
    available_tools: list[set[str]] = []
    background_prompts: list[str] = []

    async def reply(**kwargs: Any) -> LLMResponse:
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("整理新完成的对话"):
            background_prompts.append(messages[1]["content"])
            return LLMResponse(content=(
                '{"profile":{"content":"Always prefer uv","turn":4,"evidence":"prefer uv"}}'
            ))
        available_tools.append({item["function"]["name"] for item in kwargs["tools"]})
        return LLMResponse(content="OK")

    provider.can_resume_conversation_state.return_value = False
    provider.chat_with_retry = AsyncMock(side_effect=reply)
    loop = _make_loop(tmp_path, provider=provider, memory_extraction_enabled=True,
                      memory_services=services)
    assert loop._memory_review is not None
    loop._memory_review._idle_seconds = 0
    assert loop.sessions._delete_session_observer is not None
    assert loop.auto_compact._quick_facts_hook is None
    key = "cli:review"
    try:
        await loop.process_direct("不要记住私密代号", key)
        for _ in range(4):
            await loop.process_direct("Hello", key)
        await loop.process_direct("Remember: I always prefer uv", key)
        await loop.finish_memory_review(key)
        assert "runtime_memory" not in available_tools[0]
        assert "memory_space_remember" not in available_tools[1]
        assert "memory_space_remember" in available_tools[-1]
        assert len(background_prompts) == 1
        assert "私密代号" not in background_prompts[0]
        with services.database.connect() as conn:
            rows = project_runtime_memory(conn, target="user", workspace_ids=("default",), branch=None)
        assert [row.content for row in rows] == ["Always prefer uv"]
        assert loop.sessions.delete_session(key)
        await loop.finish_memory_review(key)
        assert len(background_prompts) == 1
    finally:
        await loop.aclose()


def test_explicit_extractor_provider_preserves_session_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("threadkeep.memory.extractor.MemoryExtractor", _RecordingExtractor)
    loop = _make_loop(tmp_path, memory_extraction_enabled=True)
    provider = loop.memory_extractor_provider
    assert provider is not None
    assert provider("webui:12345").user_id == ScratchpadWriter.user_id_for_key("webui:12345")
