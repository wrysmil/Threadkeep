from datetime import datetime, timezone

import pytest

from threadkeep.agent.tools.context import RequestContext, ToolContext, request_context
from threadkeep.agent.tools.memory_graph import MemoryLinkTool, MemoryRelatedTool
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory
from threadkeep.memory.semantic_graph import link_memory, list_graph, list_related


def make_memory(identifier: str, workspace: str = "ws") -> Memory:
    now = datetime.now(timezone.utc).isoformat()
    return Memory(id=identifier, content=f"内容 {identifier}", created_at=now, updated_at=now, workspace_id=workspace)


def test_graph_migration_link_is_idempotent_and_scoped(tmp_path):
    database = MemoryDatabase(tmp_path)
    database.ensure_schema()
    with database.connect() as conn:
        from threadkeep.memory.repository import add_memory
        add_memory(conn, make_memory("a"))
        add_memory(conn, make_memory("b"))
        add_memory(conn, make_memory("global", "default"))
    assert link_memory(database, source_id="a", target_id="b", workspace_id="ws")["relation"] == "related"
    with database.connect() as conn:
        first_updated = conn.execute(
            "SELECT updated_at FROM memory_relations WHERE source_id = 'a' AND target_id = 'b'"
        ).fetchone()[0]
    link_memory(database, source_id="a", target_id="b", workspace_id="ws", weight=.4)
    with database.connect() as conn:
        second_updated = conn.execute(
            "SELECT updated_at FROM memory_relations WHERE source_id = 'a' AND target_id = 'b'"
        ).fetchone()[0]
    assert second_updated != first_updated
    link_memory(database, source_id="a", target_id="b", workspace_id="ws", weight=.4)
    with database.connect() as conn:
        assert conn.execute(
            "SELECT updated_at FROM memory_relations WHERE source_id = 'a' AND target_id = 'b'"
        ).fetchone()[0] == second_updated
    items, edges, total = list_graph(database, workspace_ids=("ws",))
    assert total == 2 and len(items) == 2 and len(edges) == 1 and edges[0]["weight"] == .4
    related, related_edges, _ = list_related(database, "b", workspace_ids=("ws",))
    assert [memory.id for memory in related] == ["a"] and related_edges[0]["source_id"] == "a"
    assert link_memory(database, source_id="a", target_id="global", workspace_id="ws")["target_id"] == "global"


def test_graph_rejects_invalid_or_cross_workspace_links(tmp_path):
    database = MemoryDatabase(tmp_path)
    database.ensure_schema()
    with database.connect() as conn:
        from threadkeep.memory.repository import add_memory
        add_memory(conn, make_memory("a"))
        add_memory(conn, make_memory("b", "other"))
    with pytest.raises(KeyError):
        link_memory(database, source_id="a", target_id="b", workspace_id="ws")
    with pytest.raises(ValueError):
        link_memory(database, source_id="a", target_id="a", workspace_id="ws")
    with pytest.raises(ValueError):
        link_memory(database, source_id="a", target_id="b", workspace_id="ws", weight=float("nan"))
    with pytest.raises(ValueError):
        link_memory(database, source_id="a", target_id="b", workspace_id="ws", relation=" ")
    with pytest.raises(ValueError):
        link_memory(database, source_id="a", target_id="b", workspace_id="ws", relation="x" * 81)


def test_related_limit_keeps_all_edges_for_selected_neighbors(tmp_path):
    database = MemoryDatabase(tmp_path)
    database.ensure_schema()
    with database.connect() as conn:
        from threadkeep.memory.repository import add_memory
        for ident in ("root", "a", "b"):
            add_memory(conn, make_memory(ident))
    link_memory(database, source_id="root", target_id="a", workspace_id="ws", relation="one")
    link_memory(database, source_id="root", target_id="a", workspace_id="ws", relation="two")
    link_memory(database, source_id="root", target_id="b", workspace_id="ws", relation="one")
    items, edges, total = list_related(database, "root", workspace_ids=("ws",), limit=1)
    assert [item.id for item in items] == ["a"]
    assert total == 2
    assert {edge["target_id"] for edge in edges} == {"a"}
    assert {edge["relation"] for edge in edges} == {"one", "two"}


@pytest.mark.asyncio
async def test_graph_tools_use_runtime_database_and_session_visibility(tmp_path):
    database = MemoryDatabase(tmp_path)
    database.ensure_schema()
    with database.connect() as conn:
        from threadkeep.memory.repository import add_memory
        add_memory(conn, make_memory("source"))
        add_memory(conn, make_memory("global", "default"))
    attrs = {
        "runtime_memory_database": lambda: database,
        "memory_workspace_ids": lambda key: ("default", "ws") if key == "session" else ("default",),
        "memory_write_enabled": lambda: True,
    }
    context = ToolContext(config=object(), workspace="/ignored/path", attributes=attrs)  # type: ignore[arg-type]
    link = MemoryLinkTool.create(context)
    related = MemoryRelatedTool.create(context)
    with request_context(RequestContext(channel="test", chat_id="1", session_key="session")):
        result = await link.execute(source_id="source", target_id="global")
        assert '"target_id": "global"' in result
        result = await related.execute(id="global")
    assert '"source_id": "source"' in result
