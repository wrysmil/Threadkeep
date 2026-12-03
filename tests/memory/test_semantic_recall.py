from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from nanobot.agent.tools.memory_search import MemoryRecallTool
from nanobot.memory import repository
from nanobot.memory.database import MemoryDatabase
from nanobot.memory.models import Memory, MemoryType
from nanobot.memory.repository import add_memory
from nanobot.memory.semantic_recall import recall_semantic


def _memory(memory_id: str, content: str, *, workspace_id: str = "default", type: MemoryType = MemoryType.FACT) -> Memory:
    return Memory(
        id=memory_id,
        content=content,
        created_at=datetime.now(timezone.utc).isoformat(),
        workspace_id=workspace_id,
        type=type,
    )


@pytest.fixture
def database(tmp_path):
    database = MemoryDatabase(tmp_path)
    database.ensure_schema()
    with database.connect() as conn:
        add_memory(conn, _memory("a", "用户喜欢红茶", type=MemoryType.PREFERENCE))
        add_memory(conn, _memory("b", "用户喜欢咖啡", workspace_id="project-b"))
        add_memory(conn, _memory("c", "用户喜欢红茶和蛋糕"))
    return database


def test_recall_modes_filter_before_limit(database):
    rows = recall_semantic(
        database,
        "红茶",
        mode="keyword",
        limit=1,
        workspace_ids=("default",),
        memory_type=MemoryType.PREFERENCE,
    )
    assert [memory.id for memory, _score in rows] == ["a"]

    literal = recall_semantic(database, "红茶", mode="basic", workspace_ids=("default",))
    assert {memory.id for memory, _score in literal} == {"a", "c"}
    assert recall_semantic(database, "红茶X", mode="basic", workspace_ids=("default",)) == []


def test_recall_rejects_unknown_mode_and_empty_query(database):
    assert recall_semantic(database, " ", workspace_ids=("default",)) == []
    with pytest.raises(ValueError, match="mode"):
        recall_semantic(database, "红茶", mode="unknown")


def test_smart_recall_uses_active_vector_store(database, monkeypatch):
    class FakeStore:
        def search(self, query, *, limit):
            assert query == "红茶"
            return [("c", 0.99)]

    monkeypatch.setattr(
        "nanobot.memory.vector.indexer.get_active_store",
        lambda: FakeStore(),
    )
    rows = recall_semantic(database, "红茶", mode="smart", workspace_ids=("default",))
    assert rows[0][0].id == "c"


def test_keyword_type_filter_is_pushed_before_limit(database, monkeypatch):
    original = repository.search_memories
    seen = {}

    def wrapped(conn, query, **kwargs):
        seen["type"] = kwargs.get("type")
        return original(conn, query, **kwargs)

    monkeypatch.setattr(repository, "search_memories", wrapped)
    rows = recall_semantic(
        database,
        "红茶",
        mode="keyword",
        memory_type=MemoryType.PREFERENCE,
        workspace_ids=("default",),
    )
    assert seen["type"] is MemoryType.PREFERENCE
    assert [memory.id for memory, _score in rows] == ["a"]


@pytest.mark.asyncio
async def test_memory_recall_tool_returns_structured_stable_ids(database):
    tool = MemoryRecallTool(lambda: database, lambda _session: ("default",))
    result = json.loads(await tool.execute(query="红茶", mode="keyword"))
    assert result["items"][0]["id"] == "a"
    assert result["items"][0]["workspace_id"] == "default"
    assert "relevance" in result["items"][0]
