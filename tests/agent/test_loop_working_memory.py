"""Active runtime-memory prompt wiring; scratchpad is historical-only."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from threadkeep.agent.loop import AgentLoop
from threadkeep.bus.queue import MessageBus
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import RuntimeMemoryEntry, RuntimeMemoryImportance, RuntimeMemoryTarget
from threadkeep.memory.repository import add_runtime_memory
from threadkeep.providers.base import LLMProvider
from threadkeep.webui.memory_services import MemoryServices


def _loop(tmp_path: Path, *, enabled: bool = True) -> AgentLoop:
    provider = MagicMock(spec=LLMProvider)
    provider.get_default_model.return_value = "test-model"
    provider.generation = SimpleNamespace(max_tokens=4096, temperature=0.1, reasoning_effort=None)
    return AgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path,
                     model="test-model", context_window_tokens=128_000,
                     memory_extraction_enabled=enabled)


def _services(tmp_path: Path) -> MemoryServices:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(workspace_id="default", database=database)


def test_active_loop_has_no_working_memory_reader(tmp_path: Path) -> None:
    loop = _loop(tmp_path)
    assert not hasattr(loop, "_compute_working_memory_section")
    assert loop.consolidator._working_memory_section_for_key is None


def test_compaction_does_not_load_historical_scratchpad(tmp_path: Path) -> None:
    services = _services(tmp_path)
    with services.database.connect() as conn:
        conn.execute(
            "INSERT INTO scratchpad (user_id, workspace_id, current_focus, updated_at) VALUES (?, ?, ?, ?)",
            ("default", "default", "旧草稿不应注入", "2026-01-01T00:00:00+00:00"),
        )
    loop = _loop(tmp_path)
    loop._memory_services = services
    ctx = SimpleNamespace(
        session_key="cli:direct", metadata={},
        msg=SimpleNamespace(channel="cli", metadata={}), session=None,
    )
    assert loop._compute_runtime_memory_section(ctx) == ""


def test_runtime_memory_rules_remain_active(tmp_path: Path) -> None:
    services = _services(tmp_path)
    with services.database.connect() as conn:
        add_runtime_memory(conn, RuntimeMemoryEntry(
            id="rule-1", content="必须先运行测试", importance=RuntimeMemoryImportance.CRITICAL,
            target=RuntimeMemoryTarget.MEMORY, workspace_id="default",
        ))
    loop = _loop(tmp_path)
    loop._memory_services = services
    ctx = SimpleNamespace(
        session_key="cli:direct", metadata={},
        msg=SimpleNamespace(channel="cli", metadata={}), session=None,
    )
    assert "必须先运行测试" in loop._compute_runtime_memory_section(ctx)
