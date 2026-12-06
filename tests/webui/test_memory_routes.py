"""Integration tests for the memory settings domain handler.

These exercise ``MemorySettingsHandler.handle`` directly with real operations
backed by a temporary ``MemoryDatabase``: reads go through ``list_memories`` /
type in ``memory_api`` and mutations through ``create_memory`` / etc.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory
from threadkeep.memory.repository import add_memory
from threadkeep.webui import memory_api
from threadkeep.webui.memory_routes import (
    MemorySettingsHandler,
    MemorySettingsOperations,
)
from threadkeep.webui.memory_services import MemoryServices
from threadkeep.webui.settings_contracts import SettingsRequest, SettingsRouteResult


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(workspace_id="default", database=database)


@pytest.fixture
def operations(services: MemoryServices) -> MemorySettingsOperations:
    return MemorySettingsOperations(
        list_memories=partial(memory_api.list_memories_payload, services),
        search_memories=partial(memory_api.search_memories_payload, services),
        fetch_memory=partial(memory_api.fetch_memory_payload, services),
        fetch_stats=partial(memory_api.stats_payload, services),
        create_memory=partial(memory_api.create_memory, services),
        update_memory=partial(memory_api.update_memory, services),
        delete_memory=partial(memory_api.delete_memory, services),
        review_memory=partial(memory_api.mark_memory_reviewed, services),
        restore_memory=partial(memory_api.restore_memory, services),
        # reindex/sync 不注入依赖：走 memory_api 内部进程级 fallback，与生产同构。
        reindex_vector=partial(memory_api.reindex_vector, services),
        sync_vector=partial(memory_api.sync_vector, services),
        refresh_memory_md=partial(memory_api.refresh_memory_md, services),  # 🆕 WU-4
        get_memory_md_content=partial(memory_api.get_memory_md_content, services),  # 🆕 WU-6
    )


@pytest.fixture
def handler(operations: MemorySettingsOperations) -> MemorySettingsHandler:
    return MemorySettingsHandler(operations)


def _request(
    query: Mapping[str, list[str]] | None = None,
    payload: dict[str, Any] | None = None,
) -> SettingsRequest:
    return SettingsRequest(query=dict(query or {}), payload=payload)


# ---- reads ------------------------------------------------------------------


def test_handle_memory_list_returns_items(handler, operations):
    mid = operations.create_memory(content="hi", type="fact")["memory"]["id"]
    result = handler.handle("memory-list", _request())
    assert isinstance(result, SettingsRouteResult)
    assert result.error is None
    assert any(item["id"] == mid for item in result.payload["items"])


def test_handle_memory_search_accepts_q(handler, operations):
    operations.create_memory(content="Python 偏好", type="fact")
    result = handler.handle("memory-search", _request(query={"q": ["Python"]}))
    assert result.error is None
    assert result.payload["query"] == "Python"
    assert len(result.payload["items"]) >= 1


def test_handle_memory_search_rejects_empty_q(handler):
    result = handler.handle("memory-search", _request(query={"q": [""]}))
    assert result.status == 400
    assert result.error


def test_handle_memory_get_unknown_id_returns_404(handler):
    result = handler.handle("memory-get", _request(query={"id": ["missing"]}))
    assert result.status == 404


def test_handle_memory_stats(handler, operations):
    operations.create_memory(content="a", type="fact")
    operations.create_memory(content="b", type="preference")
    result = handler.handle("memory-stats", _request())
    assert result.payload["total"] == 2
    assert result.payload["by_type"]["fact"] == 1
    assert result.payload["by_type"]["preference"] == 1


# ---- mutations --------------------------------------------------------------


def test_handle_memory_create_via_payload(handler):
    result = handler.handle(
        "memory-create",
        _request(payload={"content": "新", "type": "rule", "priority": "long_term"}),
    )
    assert result.error is None
    assert result.payload["memory"]["content"] == "新"
    assert result.payload["memory"]["source"] == "manual"


def test_handle_memory_create_rejects_invalid_type(handler):
    result = handler.handle(
        "memory-create",
        _request(payload={"content": "x", "type": "garbage"}),
    )
    assert result.status == 400


def test_handle_memory_update_with_payload(handler, operations):
    mem_id = operations.create_memory(content="原", type="fact")["memory"]["id"]
    result = handler.handle(
        "memory-update",
        _request(query={"id": [mem_id]}, payload={"content": "新", "importance_score": 0.9}),
    )
    assert result.error is None
    assert result.payload["memory"]["content"] == "新"
    assert abs(result.payload["memory"]["importance_score"] - 0.9) < 1e-9


def test_handle_memory_delete_via_query(handler, operations):
    mem_id = operations.create_memory(content="a", type="fact")["memory"]["id"]
    result = handler.handle("memory-delete", _request(query={"id": [mem_id]}))
    assert result.error is None
    assert result.payload["ok"] is True


def test_handle_memory_restore_clears_expiry(handler, operations, services):
    from threadkeep.memory.repository import get_memory

    mem_id = operations.create_memory(content="已归档的事实", type="fact")["memory"]["id"]
    with services.database.connect() as conn:
        conn.execute(
            "UPDATE memories SET expires_at = '2025-01-01T00:00:00+00:00' WHERE id = ?",
            (mem_id,),
        )

    result = handler.handle("memory-restore", _request(payload={"id": mem_id}))

    assert result.error is None
    assert result.payload["memory"]["expires_at"] is None
    with services.database.connect() as conn:
        assert get_memory(conn, mem_id).expires_at is None  # type: ignore[union-attr]


def test_handle_memory_restore_without_service_returns_503():
    minimal = MemorySettingsOperations(
        list_memories=lambda **_: {},
        search_memories=lambda *_, **__: {},
        fetch_memory=lambda _id: {},
        fetch_stats=lambda: {},
        create_memory=lambda **_: {},
        update_memory=lambda _id, **__: {},
        delete_memory=lambda _id: {},
        reindex_vector=lambda: {},
        sync_vector=lambda: {},
        refresh_memory_md=lambda: {},
        get_memory_md_content=lambda: {},
    )
    result = MemorySettingsHandler(minimal).handle(
        "memory-restore", _request(payload={"id": "any"})
    )
    assert result.status == 503


@pytest.mark.parametrize("action", [
    "episode-list", "episode-get", "episode-update", "episode-delete",
    "scratchpad-get", "scratchpad-save",
])
def test_retired_memory_actions_return_404(handler, action):
    result = handler.handle(action, _request(query={"id": ["historical"]}))
    assert result.status == 404


def test_handle_memory_unknown_action_returns_404(handler):
    result = handler.handle("memory-frobnicate", _request())
    assert result.status == 404


def test_handle_memory_list_combines_all_query_filters(handler, operations):
    created = operations.create_memory(content="Python 规则", type="rule")
    project = created["memory"]["workspace_id"]
    operations.create_memory(content="Rust 规则", type="rule")
    result = handler.handle("memory-list", _request(query={
        "q": ["Python"], "origin": ["manual"], "workspace": [project],
        "priority": ["long_term"], "type": ["rule"], "order": ["updated"],
    }))
    assert result.status == 200
    assert result.payload["total"] == 1
    assert result.payload["items"][0]["id"] == created["memory"]["id"]


def test_handle_memory_filters_reject_arbitrary_workspace_path(handler):
    result = handler.handle("memory-list", _request(query={"workspace": ["D:/private"]}))
    assert result.status == 400


def test_handle_memory_create_allows_explicit_unassigned_workspace(handler):
    result = handler.handle("memory-create", _request(payload={
        "content": "不属于项目的记忆", "workspace": "unassigned",
    }))
    assert result.status == 200
    assert result.payload["memory"]["workspaces"] == []


def test_handle_memory_update_forwards_workspace(handler, operations, services):
    with services.database.connect() as conn:
        add_memory(conn, Memory("known", "项目记忆", "now", workspace_id="ws-a"))
    memory_id = operations.create_memory(content="归属待改")["memory"]["id"]
    result = handler.handle("memory-update", _request(
        query={"id": [memory_id]}, payload={"workspace": "ws-a"},
    ))
    assert result.status == 200
    assert result.payload["memory"]["workspace_id"] == "ws-a"
    invalid = handler.handle("memory-update", _request(
        query={"id": [memory_id]}, payload={"workspace": "unknown"},
    ))
    assert invalid.status == 400


def test_handle_memory_delete_maps_locked_store_to_retryable_503(operations):
    """SQLite 写锁竞争不能变成不可解释的 500（真机 delete 报错过）。"""
    import dataclasses
    import sqlite3

    def locked(_memory_id: str) -> dict[str, Any]:
        raise sqlite3.OperationalError("database is locked")

    handler = MemorySettingsHandler(dataclasses.replace(operations, delete_memory=locked))
    result = handler.handle("memory-delete", _request(payload={"id": "any"}))

    assert result.status == 503
    assert result.error is not None and "busy" in result.error
