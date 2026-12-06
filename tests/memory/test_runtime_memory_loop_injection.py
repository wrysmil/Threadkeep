"""运行时记忆端到端注入：数据库写入 → ``_build_turn`` → system prompt。

``test_runtime_memory_injection.py`` 只覆盖 ``render_runtime_memory_section``
纯函数；这里补上真实 ``AgentLoop`` 的回合构建链路：

1. 用 ``MemoryDatabase(tmp_path)`` 建库并写入画像 + 工作规则；
2. 装配真实 ``AgentLoop``（复用 ``test_loop_wiring.py`` 的最小构造方式），
   记忆服务指向同一个数据库；
3. 走 ``AgentLoop._dispatch`` → ``_build_turn``，从最终的 system prompt 断言
   三段内容与「画像在规则之前」的顺序；
4. 关闭记忆总开关（``memory_enabled_provider`` 返回 False）后同一路径不再
   出现运行时记忆段。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from threadkeep.agent.loop import AgentLoop
from threadkeep.agent.runner import AgentRunResult
from threadkeep.bus.events import InboundMessage
from threadkeep.bus.queue import MessageBus
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.runtime import apply_runtime_mutation
from threadkeep.providers.base import LLMProvider
from threadkeep.webui.memory_services import MemoryServices

_SESSION_KEY = "feishu:c1"
_USER_PROFILE = "回复先给结论"
_WORK_RULE = "文档一律用中文"


# ---------------------------------------------------------------------------
# 构造辅助（对齐 tests/memory/test_loop_wiring.py 的最小装配）
# ---------------------------------------------------------------------------


def _make_provider() -> MagicMock:
    provider = MagicMock(spec=LLMProvider)
    provider.get_default_model.return_value = "test-model"
    provider.generation = SimpleNamespace(
        max_tokens=4096, temperature=0.1, reasoning_effort=None
    )
    provider.estimate_prompt_tokens = MagicMock(return_value=(10_000, "test"))
    return provider


def _make_services(tmp_path: Path) -> MemoryServices:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(workspace_id="default", database=database)


def _seed_runtime_memory(services: MemoryServices) -> None:
    """走真实领域写入口，避免在测试里手写 INSERT。"""
    with services.database.connect() as conn:
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": _USER_PROFILE},
            target="user",
            workspace_id="default",
        )
        apply_runtime_mutation(
            conn,
            {"action": "add", "content": _WORK_RULE},
            target="memory",
            workspace_id="default",
        )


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


def _stub_run_result() -> AgentRunResult:
    return AgentRunResult(
        final_content="ok",
        messages=[{"role": "assistant", "content": "ok"}],
        stop_reason="completed",
    )


async def _run_turn_and_capture_system_prompt(
    loop: AgentLoop,
) -> str:
    """跑一次真实回合，返回 ``build_system_prompt`` 产出的 system prompt。

    ``runner.run`` 是唯一被替换的边界（LLM 调用）；``_dispatch`` →
    ``_process_message`` → ``_build_turn`` → ``_run_agent_loop`` 全部真实执行。
    """
    captured: dict[str, Any] = {}

    async def _fake_runner_run(spec: Any) -> AgentRunResult:
        captured["messages"] = list(spec.transcript_builder(spec.transcript_input))
        return _stub_run_result()

    loop.runner.run = _fake_runner_run  # type: ignore[method-assign]
    await loop._dispatch(
        InboundMessage(
            channel="feishu",
            sender_id="u1",
            chat_id="c1",
            content="hi",
        )
    )
    messages = captured["messages"]
    assert messages and messages[0]["role"] == "system"
    return messages[0]["content"]


# ---------------------------------------------------------------------------
# 端到端：写库 → 回合构建 → system prompt
# ---------------------------------------------------------------------------


async def test_runtime_memory_reaches_system_prompt_after_db_write(tmp_path: Path) -> None:
    services = _make_services(tmp_path)
    _seed_runtime_memory(services)
    loop = _make_loop(
        tmp_path,
        memory_extraction_enabled=True,
        memory_services=services,
    )

    system_prompt = await _run_turn_and_capture_system_prompt(loop)

    assert "## 运行时记忆" in system_prompt
    assert _USER_PROFILE in system_prompt
    assert _WORK_RULE in system_prompt
    # 画像段必须先于规则段；条目顺序也要一致。
    assert system_prompt.index("### 用户画像") < system_prompt.index("### 工作规则")
    assert system_prompt.index(_USER_PROFILE) < system_prompt.index(_WORK_RULE)


async def test_runtime_memory_absent_when_memory_toggle_off(tmp_path: Path) -> None:
    services = _make_services(tmp_path)
    _seed_runtime_memory(services)
    loop = _make_loop(
        tmp_path,
        memory_extraction_enabled=True,
        memory_services=services,
        memory_enabled_provider=lambda: False,
    )

    system_prompt = await _run_turn_and_capture_system_prompt(loop)

    assert "## 运行时记忆" not in system_prompt
    assert _USER_PROFILE not in system_prompt
    assert _WORK_RULE not in system_prompt
