"""检索侧的空间可见性：停用空间里的记忆不再进入召回。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import MemorySpace
from threadkeep.memory.repository import add_memory_space
from threadkeep.memory.retrieval.engine import RetrievalEngine


def _memory(memory_id: str, content: str, *, space_id: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        id=memory_id,
        content=content,
        workspace_id="default",
        created_at="2026-11-01T10:00:00+00:00",
        metadata={},
        space_id=space_id,
        type="fact",
    )


class _StubStore:
    def __init__(self, database: MemoryDatabase, payload: list[tuple[Any, float]]) -> None:
        self._database = database
        self._payload = payload

    def search_semantic_scored(
        self, q, *, keywords=None, limit=None, workspace_ids=None, include_inactive=False
    ):
        return self._payload

    def search_episodes(self, *, entity, limit=None, workspace_ids=None):
        return []

    def list_recent_memories(self, *, since_days, limit, workspace_ids=None):
        return [memory for memory, _score in self._payload]


@pytest.fixture
def database(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def _engine(database: MemoryDatabase, payload: list[tuple[Any, float]]) -> RetrievalEngine:
    return RetrievalEngine(store=_StubStore(database, payload), max_tokens=700)


def test_disabled_space_is_excluded_from_recall(database: MemoryDatabase) -> None:
    with database.connect() as conn:
        add_memory_space(conn, MemorySpace(id="space-on", workspace_id="default", name="在用"))
        add_memory_space(
            conn,
            MemorySpace(id="space-off", workspace_id="default", name="停用", enabled=False),
        )
    payload = [
        (_memory("m-on", "启用的空间内容", space_id="space-on"), 0.9),
        (_memory("m-off", "停用的空间内容", space_id="space-off"), 0.8),
    ]

    engine = _engine(database, payload)
    hits = _run(engine.search_hits(query="空间内容", recent_messages=[]))

    assert [hit.record_id for hit in hits] == ["m-on"]


def test_entries_without_space_stay_visible(database: MemoryDatabase) -> None:
    payload = [(_memory("m-root", "工作区根上的内容"), 0.9)]

    engine = _engine(database, payload)
    hits = _run(engine.search_hits(query="内容", recent_messages=[]))

    assert [hit.record_id for hit in hits] == ["m-root"]


def test_explicit_space_ids_scope_the_recall(database: MemoryDatabase) -> None:
    with database.connect() as conn:
        add_memory_space(conn, MemorySpace(id="space-a", workspace_id="default", name="A"))
        add_memory_space(conn, MemorySpace(id="space-b", workspace_id="default", name="B"))
    payload = [
        (_memory("m-a", "空间 A 的内容", space_id="space-a"), 0.9),
        (_memory("m-b", "空间 B 的内容", space_id="space-b"), 0.8),
    ]

    engine = _engine(database, payload)
    hits = _run(
        engine.search_hits(query="内容", recent_messages=[], space_ids=["space-a"])
    )

    assert [hit.record_id for hit in hits] == ["m-a"]


def test_time_browse_respects_space_visibility(database: MemoryDatabase) -> None:
    with database.connect() as conn:
        add_memory_space(conn, MemorySpace(id="space-on", workspace_id="default", name="在用"))
        add_memory_space(
            conn,
            MemorySpace(id="space-off", workspace_id="default", name="停用", enabled=False),
        )
    payload = [
        (_memory("m-off", "停用空间内容", space_id="space-off"), 0.9),
        (_memory("m-on", "启用空间内容", space_id="space-on"), 0.8),
    ]

    engine = _engine(database, payload)
    hits = _run(engine.search_hits(query="最近的记忆", recent_messages=[]))

    assert [hit.record_id for hit in hits] == ["m-on"]


def test_stores_without_database_are_not_filtered() -> None:
    class _PlainStore:
        def search_semantic_scored(self, q, *, keywords=None, limit=None, **kw):
            return [(_memory("m-any", "任意空间内容", space_id="space-off"), 0.9)]

        def search_episodes(self, *, entity, limit=None, workspace_ids=None):
            return []

    engine = RetrievalEngine(store=_PlainStore(), max_tokens=700)
    hits = _run(engine.search_hits(query="内容", recent_messages=[]))

    assert [hit.record_id for hit in hits] == ["m-any"]


def _run(coro):
    return asyncio.run(coro)
