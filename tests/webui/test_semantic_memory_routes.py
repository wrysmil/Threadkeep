from __future__ import annotations

from typing import Any

from threadkeep.webui.gateway_services import build_memory_operations
from threadkeep.webui.memory_routes import MemorySettingsHandler, MemorySettingsOperations
from threadkeep.webui.settings_contracts import SettingsRequest


def _ops(**overrides: Any) -> MemorySettingsOperations:
    def unavailable(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"args": args, "kwargs": kwargs}

    values = {
        name: unavailable
        for name in (
            "list_memories", "search_memories", "fetch_memory",
            "fetch_stats", "create_memory",
            "update_memory", "delete_memory",
            "reindex_vector", "sync_vector",
            "refresh_memory_md", "get_memory_md_content",
        )
    }
    values.update(overrides)
    return MemorySettingsOperations(**values)


def test_semantic_recall_route_validates_query_and_passes_mode():
    seen: dict[str, Any] = {}

    def recall(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"items": [], "total": 0, "query": kwargs["query"], "mode": kwargs["mode"]}

    handler = MemorySettingsHandler(_ops(semantic_recall=recall))
    result = handler.handle(
        "semantic-recall",
        SettingsRequest(query={"q": ["中文"], "mode": ["keyword"], "limit": ["7"]}),
    )
    assert result.status == 200
    assert seen == {"query": "中文", "mode": "keyword", "type": None, "workspace": None, "limit": 7}


def test_semantic_recall_route_rejects_empty_query():
    result = MemorySettingsHandler(_ops(semantic_recall=lambda **_: {})).handle(
        "semantic-recall", SettingsRequest(query={"q": [""]}),
    )
    assert result.status == 400


def test_semantic_recall_route_rejects_overlong_query():
    result = MemorySettingsHandler(_ops(semantic_recall=lambda **_: {})).handle(
        "semantic-recall", SettingsRequest(query={"q": ["x" * 201]}),
    )
    assert result.status == 400
    assert result.error is not None and "200" in result.error


def test_semantic_recall_route_preserves_invalid_zero_limit(tmp_path):
    operations = build_memory_operations(workspace_id="default", workspace_path=tmp_path)
    result = MemorySettingsHandler(operations).handle(
        "semantic-recall", SettingsRequest(query={"q": ["中文"], "limit": ["0"]}),
    )
    assert result.status == 400


def test_semantic_related_route_requires_id():
    result = MemorySettingsHandler(_ops(semantic_related=lambda **_: {})).handle(
        "semantic-related", SettingsRequest(query={}),
    )
    assert result.status == 400


def test_semantic_entities_route_passes_optional_entity():
    seen: dict[str, Any] = {}

    def entities(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"entities": [], "items": []}

    result = MemorySettingsHandler(_ops(semantic_entities=entities)).handle(
        "semantic-entities", SettingsRequest(query={"entity": ["ClickHouse"]}),
    )
    assert result.status == 200
    assert seen == {"entity": "ClickHouse", "workspace": None}
