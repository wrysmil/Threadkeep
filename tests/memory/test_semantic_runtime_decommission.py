from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.extractor import (
    FilteredExtractionResult,
    LLMEpisodeItem,
    LLMMemoryItem,
    MemoryExtractor,
)
from threadkeep.memory.models import Memory, MemoryType
from threadkeep.memory.retrieval.engine import RetrievalEngine


class _SemanticStore:
    def __init__(self, memory: Memory) -> None:
        self.memory = memory
        self.episodes_called = 0

    def search_semantic_scored(self, query: str, **kwargs):
        return [(self.memory, 1.0)]

    def search_episodes(self, **kwargs):
        self.episodes_called += 1
        raise AssertionError("episode channel must not be called")

    def list_recent_memories(self, **kwargs):
        return [self.memory]


@pytest.mark.asyncio
async def test_retrieval_does_not_call_episode_channel() -> None:
    memory = Memory(
        id="m1", content="语义记忆", type=MemoryType.FACT, workspace_id="default",
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    store = _SemanticStore(memory)
    hits = await RetrievalEngine(store=store, brain=None).search_hits(
        query="语义", recent_messages=[], limit=5,
    )
    assert [hit.record_id for hit in hits] == ["m1"]
    assert store.episodes_called == 0


def test_historical_persist_can_still_replay_legacy_episode_candidate(tmp_path: Path) -> None:
    database = MemoryDatabase(tmp_path)
    database.ensure_schema()
    extractor = object.__new__(MemoryExtractor)
    extractor.database = database
    extractor.workspace_id = "default"
    extractor.user_id = "user"
    extractor._clock = None
    session = SimpleNamespace(
        key="test:session", metadata={}, messages=[],
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    item = LLMMemoryItem(content="请使用中文", type="fact")
    result = extractor._persist(
        FilteredExtractionResult(
            memories=[item], episode=LLMEpisodeItem(summary="历史候选"),
        ),
        session,
        "idle",
    )
    assert len(result.memory_ids) == 1
    # Direct persistence remains available for offline migration/replay. The
    # active batch path never supplies an episode candidate (covered above).
    assert len(result.episode_ids) == 1
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 1


def test_working_memory_writer_is_not_used_for_active_turn() -> None:
    # The loop-level gate is now an explicit empty section. This regression
    # guards the retired scratchpad from becoming an active prompt dependency.
    from threadkeep.agent.loop import AgentLoop

    assert not hasattr(AgentLoop, "_compute_working_memory_section")
