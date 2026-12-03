from __future__ import annotations

from pathlib import Path

from nanobot.memory.database import MemoryDatabase
from nanobot.memory.models import Memory, MemoryType
from nanobot.memory.repository import add_memory
from nanobot.webui import memory_api
from nanobot.webui.memory_services import MemoryServices


def _services(tmp_path: Path) -> MemoryServices:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(
        workspace_id="default",
        database=database,
        project_scopes=lambda: [{"id": "empty-project", "name": "Empty project"}],
        session_metadata=lambda session_id: {
            "metadata": {"title": f"Session {session_id}"},
        },
    )


def _memory(mid: str, *, content: str, metadata: dict | None = None, subject: str = "") -> Memory:
    return Memory(
        id=mid,
        content=content,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        type=MemoryType.FACT,
        workspace_id="default",
        subject=subject,
        metadata=metadata or {},
    )


def test_semantic_entities_uses_active_memories_and_nfkc_casefold(tmp_path: Path):
    services = _services(tmp_path)
    with services.database.connect() as conn:
        add_memory(conn, _memory(
            "one", content="one", subject="ClickHouse",
            metadata={"entities": ["ＡＰＩ", "clickhouse"]},
        ))
        add_memory(conn, _memory("two", content="two", metadata={"entities": "unsafe"}))
        conn.execute("UPDATE memories SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = 'two'")

    result = memory_api.semantic_entities_payload(services)
    assert result["entities"] == [
        {"name": "API", "count": 1},
        {"name": "ClickHouse", "count": 1},
    ]
    selected = memory_api.semantic_entities_payload(services, entity="ｃｌｉｃｋｈｏｕｓｅ")
    assert [item["id"] for item in selected["items"]] == ["one"]


def test_semantic_recall_payload_preserves_session_context(tmp_path: Path, monkeypatch):
    services = _services(tmp_path)
    memory = _memory(
        "one", content="use Python", metadata={"provenance": {"session_id": "abc"}},
    )

    monkeypatch.setattr(
        "nanobot.memory.semantic_recall.recall_semantic",
        lambda *args, **kwargs: [(memory, 0.75)],
    )
    result = memory_api.semantic_recall_payload(
        services, "Python", mode="keyword", type="fact", limit=10,
    )
    assert result["items"][0]["id"] == "one"
    assert result["items"][0]["session_title"] == "Session abc"
    assert result["items"][0]["relevance"] == 0.75


def test_semantic_workspace_accepts_registered_empty_project(tmp_path: Path, monkeypatch):
    services = _services(tmp_path)
    monkeypatch.setattr(
        "nanobot.memory.semantic_recall.recall_semantic",
        lambda *args, **kwargs: [],
    )
    result = memory_api.semantic_recall_payload(
        services, "anything", workspace="empty-project",
    )
    assert result["items"] == []


def test_semantic_entities_filters_by_registered_workspace(tmp_path: Path):
    services = _services(tmp_path)
    shared = _memory("shared", content="Global", subject="API")
    project = _memory("project", content="Scoped", subject="API")
    project.workspace_id = "empty-project"
    with services.database.connect() as conn:
        add_memory(conn, shared)
        add_memory(conn, project)

    selected = memory_api.semantic_entities_payload(
        services, entity="api", workspace="empty-project",
    )
    assert selected["entities"] == [{"name": "API", "count": 1}]
    assert [item["id"] for item in selected["items"]] == ["project"]
    assert selected["items"][0]["workspaces"][0]["name"] == "Empty project"


def test_semantic_content_accepts_first_memory_in_registered_workspace(tmp_path: Path):
    services = _services(tmp_path)
    assert memory_api.list_memories_payload(services, workspace="empty-project")["items"] == []
    graph = memory_api.semantic_graph_payload(services)
    assert [option["id"] for option in graph["workspace_options"]] == ["default", "empty-project"]
    created = memory_api.create_memory(
        services, content="First project memory", workspace="empty-project",
    )["memory"]
    assert created["workspace_id"] == "empty-project"
    assert created["workspaces"][0]["name"] == "Empty project"
