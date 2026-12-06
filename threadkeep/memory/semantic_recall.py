"""Structured semantic-memory recall shared by the Agent and WebUI."""

from __future__ import annotations

from collections.abc import Sequence

from threadkeep.memory import repository
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory, MemoryType
from threadkeep.memory.retrieval.store_adapter import MemoryStoreAdapter

_MODES = frozenset({"smart", "keyword", "basic"})
MAX_QUERY_CHARS = 200


def recall_semantic(
    database: MemoryDatabase,
    query: str,
    *,
    mode: str = "smart",
    limit: int = 10,
    workspace_ids: Sequence[str] | None = None,
    memory_type: str | MemoryType | None = None,
    record_access: bool = False,
) -> list[tuple[Memory, float]]:
    """Return current memories ordered by the selected recall strategy.

    ``record_access=True`` 供 Agent 按需召回使用：命中即刷新
    ``last_accessed_at`` / ``access_count``，让衰减把「刚查过」的记忆排除在
    归档线外。管理页检索默认 ``False``，只读快照不计访问。
    """
    text = query.strip()[:MAX_QUERY_CHARS]
    if not text:
        return []
    if mode not in _MODES:
        raise ValueError("mode must be one of smart, keyword or basic")
    cap = max(1, min(int(limit), 50))
    type_value = MemoryType(memory_type) if isinstance(memory_type, str) else memory_type
    if mode == "smart":
        from threadkeep.memory.vector.indexer import get_active_store

        candidates = MemoryStoreAdapter(
            database, vector_store=get_active_store()
        ).search_semantic_scored(
            text,
            limit=cap,
            workspace_ids=workspace_ids,
            memory_type=type_value,
            include_inactive=False,
        )
    else:
        with database.connect() as conn:
            if mode == "keyword":
                lexical_hits = repository.search_lexical_recall(
                    conn,
                    text,
                    type=type_value,
                    workspace_ids=workspace_ids,
                    limit=cap,
                    include_inactive=False,
                )
                memories = [memory for memory, _score in lexical_hits]
            else:
                # basic is intentionally literal. It must not use the repository's
                # Chinese four-character fallback or FTS query parser.
                memories = [
                    memory
                    for memory in repository.list_memories(
                        conn,
                        workspace_ids=workspace_ids,
                        type=type_value,
                        order_by="importance",
                        include_inactive=False,
                    )
                    if text.casefold() in memory.content.casefold()
                ][:max(cap * 5, 50)]
        candidates = [(memory, 1.0 / (index + 1)) for index, memory in enumerate(memories)]

    results: list[tuple[Memory, float]] = []
    for memory, relevance in candidates:
        if type_value is not None and memory.type != type_value:
            continue
        results.append((memory, float(relevance)))
        if len(results) >= cap:
            break
    if record_access and results:
        with database.connect() as conn:
            repository.touch_memories(conn, [memory.id for memory, _ in results])
    return results
