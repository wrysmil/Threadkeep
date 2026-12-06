"""Small, workspace-scoped graph over semantic memories."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from threadkeep.memory import repository
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory
from threadkeep.memory.provenance import memory_visibility_ids


def _visible_memory(
    conn: Any, memory_id: str, workspace_ids: Sequence[str] | None
) -> Memory | None:
    return repository.get_current_memory(
        conn, memory_id, workspace_ids=workspace_ids, include_inactive=False
    )


def _edge(row: Any) -> dict[str, Any]:
    return {
        "source_id": str(row["source_id"]),
        "target_id": str(row["target_id"]),
        "relation": str(row["relation"]),
        "weight": float(row["weight"]),
    }


def link_memory(
    database: MemoryDatabase,
    *,
    source_id: str,
    target_id: str,
    workspace_id: str,
    relation: str = "related",
    weight: float = 1.0,
) -> dict[str, Any]:
    """Create or update one directed relation after exact workspace checks."""
    source_id = str(source_id).strip()
    target_id = str(target_id).strip()
    relation = str(relation or "related").strip().lower()
    if not relation or len(relation) > 80:
        raise ValueError("relation must be 1 to 80 characters")
    if not source_id or not target_id:
        raise ValueError("source_id and target_id are required")
    if source_id == target_id:
        raise ValueError("a memory cannot link to itself")
    try:
        weight = float(weight)
    except (TypeError, ValueError) as exc:
        raise ValueError("weight must be a finite number between 0 and 1") from exc
    if not math.isfinite(weight) or not 0 <= weight <= 1:
        raise ValueError("weight must be a finite number between 0 and 1")
    workspace_id = str(workspace_id or "").strip()
    if not workspace_id:
        raise ValueError("current writable workspace is required")
    now = datetime.now(timezone.utc).isoformat()
    with database.connect() as conn:
        # Endpoint checks and the upsert share one write transaction.  The source
        # must belong to the writable project, while the target may be global or
        # visible in that project.
        conn.execute("BEGIN IMMEDIATE")
        source = _visible_memory(conn, source_id, (workspace_id,))
        target = _visible_memory(conn, target_id, memory_visibility_ids(workspace_id))
        if source is None or target is None:
            raise KeyError("source must be current in the writable workspace and target must be visible")
        conn.execute(
            """
            INSERT INTO memory_relations
                (source_id, target_id, relation, weight, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id, target_id, relation) DO UPDATE SET
                weight = excluded.weight,
                updated_at = CASE WHEN memory_relations.weight = excluded.weight
                    THEN memory_relations.updated_at ELSE excluded.updated_at END
            """,
            (source_id, target_id, relation, weight, now, now),
        )
    return {
        "source_id": source_id,
        "target_id": target_id,
        "relation": relation,
        "weight": weight,
    }


def list_graph(
    database: MemoryDatabase,
    *,
    workspace_ids: Sequence[str] | None = None,
    limit: int = 100,
) -> tuple[list[Memory], list[dict[str, Any]], int]:
    cap = max(1, min(1000, int(limit)))
    with database.connect() as conn:
        conn.execute("BEGIN")
        condition, params = repository._workspace_ids_condition(  # pyright: ignore[reportPrivateUsage]
            "memories.workspace_id", workspace_ids,
        )
        clauses = [repository.current_memory_sql("memories")]
        if condition:
            clauses.append(condition)
            clauses_params = [*params]
        else:
            clauses_params = []
        flat = " ".join(repository._SELECT_MEMORY_COLUMNS.split())  # pyright: ignore[reportPrivateUsage]
        total = int(conn.execute(
            f"SELECT COUNT(*) FROM memories WHERE {' AND '.join(clauses)}", clauses_params
        ).fetchone()[0])
        rows = conn.execute(
            f"SELECT {flat} FROM memories WHERE {' AND '.join(clauses)} "
            "ORDER BY importance_score DESC, updated_at DESC, id LIMIT ?",
            [*clauses_params, cap],
        ).fetchall()
        items = [repository._row_to_memory(row) for row in rows]  # pyright: ignore[reportPrivateUsage]
        ids = [item.id for item in items]
        if not ids:
            return [], [], total
        marks = ",".join("?" for _ in ids)
        edge_rows = conn.execute(
            f"SELECT source_id,target_id,relation,weight FROM memory_relations "
            f"WHERE source_id IN ({marks}) AND target_id IN ({marks}) "
            "ORDER BY weight DESC, source_id, target_id, relation",
            [*ids, *ids],
        ).fetchall()
        return items, [_edge(row) for row in edge_rows], total


def list_related(
    database: MemoryDatabase,
    memory_id: str,
    *,
    workspace_ids: Sequence[str] | None = None,
    limit: int = 50,
) -> tuple[list[Memory], list[dict[str, Any]], int]:
    cap = max(1, min(500, int(limit)))
    with database.connect() as conn:
        conn.execute("BEGIN")
        root = _visible_memory(conn, str(memory_id), workspace_ids)
        if root is None:
            raise KeyError("memory is not visible or no longer current")
        rows = conn.execute(
            """
            SELECT source_id,target_id,relation,weight
            FROM memory_relations
            WHERE source_id = ? OR target_id = ?
            ORDER BY weight DESC, source_id, target_id, relation
            """,
            (root.id, root.id),
        ).fetchall()
        # Resolve all neighbors in one snapshot query, then apply the neighbor
        # cap.  Filtering edges after selection keeps every relation for each
        # returned neighbor and avoids returning an edge without its node.
        def neighbor_id(row: Any) -> str:
            return str(row["target_id"] if row["source_id"] == root.id else row["source_id"])

        ids = list(dict.fromkeys(neighbor_id(row) for row in rows))
        if ids:
            marks = ",".join("?" for _ in ids)
            condition, condition_params = repository._workspace_ids_condition(  # pyright: ignore[reportPrivateUsage]
                "m.workspace_id", workspace_ids,
            )
            clauses = [f"m.id IN ({marks})", repository.current_memory_sql("m")]
            if condition:
                clauses.append(condition)
                condition_params = [*ids, *condition_params]
            else:
                condition_params = [*ids]
            visible_ids = {
                row["id"] for row in conn.execute(
                    f"SELECT m.id FROM memories m WHERE {' AND '.join(clauses)}", condition_params
                ).fetchall()
            }
            ids = [ident for ident in ids if ident in visible_ids]
        total = len(ids)
        ids = ids[:cap]
        selected = set(ids)
        visible_edges = [_edge(row) for row in rows if neighbor_id(row) in selected]
        if not ids:
            return [], [], 0
        marks = ",".join("?" for _ in ids)
        flat = " ".join(repository._SELECT_MEMORY_COLUMNS.split())  # pyright: ignore[reportPrivateUsage]
        memory_rows = conn.execute(
            f"SELECT {flat} FROM memories WHERE id IN ({marks})", ids
        ).fetchall()
        by_id = {row["id"]: repository._row_to_memory(row) for row in memory_rows}  # pyright: ignore[reportPrivateUsage]
        return [by_id[ident] for ident in ids if ident in by_id], visible_edges, total
