"""Pure payload conversion + CRUD action functions for the WebUI memory domain.

This module owns the JSON wire format for ``Memory`` / ``Episode`` /
``ScratchpadEntry`` dataclasses and the pure CRUD entry points consumed by
``memory_routes.py``. It deliberately does NOT depend on HTTP/WebSocket
machinery; transport lives elsewhere.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any, cast

from loguru import logger

from threadkeep.memory.models import (
    Episode,
    EpisodeOutcome,
    Memory,
    MemoryPriority,
    MemoryType,
    RuntimeMemoryEntry,
    ScratchpadEntry,
)
from threadkeep.memory.provenance import memory_visibility_ids
from threadkeep.memory.repository import (
    add_memory,
    get_episode,
    get_memory,
    get_scratchpad,
    list_episodes,
    list_memories,
    list_memories_by_session,
    upsert_scratchpad,
)
from threadkeep.memory.repository import (
    delete_episode as _repo_delete_episode,
)
from threadkeep.memory.repository import (
    delete_memory as _repo_delete_memory,
)
from threadkeep.memory.repository import (
    update_episode as _repo_update_episode,
)
from threadkeep.memory.repository import (
    update_memory as _repo_update_memory,
)
from threadkeep.memory.vector.indexer import (
    get_active_indexer,
    get_active_store,
    index_memory_best_effort,
    remove_memory_best_effort,
)
from threadkeep.webui.memory_presentation import (
    PresentationContext,
    episode_in_store,
    filter_result,
    workspace_options,
)
from threadkeep.webui.memory_services import MemoryServices
from threadkeep.webui.settings_contracts import WebUISettingsError

_DEFAULT_USER_ID = "default"
_VALID_MEMORY_TYPES = {t.value for t in MemoryType}
_VALID_MEMORY_PRIORITIES = {p.value for p in MemoryPriority}
_VALID_OUTCOMES = {o.value for o in EpisodeOutcome}


class WebUIMemoryError(WebUISettingsError):
    """User-facing memory validation failure with an explicit HTTP status.

    Subclass of ``WebUISettingsError`` so the settings router's single error
    path catches memory-domain failures alongside the rest of the settings API.
    """


# ---- payload converters -----------------------------------------------------


def _review_due(memory: Memory) -> bool:
    """是否已到复核期（engram 式：到期只是待复核，不是失效）。"""
    from threadkeep.memory.decay import review_due

    try:
        return review_due(memory, now=datetime.now(timezone.utc))
    except Exception:  # noqa: BLE001 - 复核状态读不到不该影响整页渲染
        return False


def memory_payload(m: Memory, context: PresentationContext | None = None) -> dict[str, Any]:
    """Serialise a ``Memory`` to the JSON shape the WebUI expects."""
    presentation = context or PresentationContext(None, [])
    metadata = m.metadata if isinstance(m.metadata, dict) else {}
    provenance = metadata.get("provenance")
    raw_session = provenance.get("session_id") if isinstance(provenance, dict) else None
    session_id = raw_session if isinstance(raw_session, str) and raw_session else None
    return {
        "id": m.id,
        "content": m.content,
        "type": m.type.value,
        "priority": m.priority.value,
        "source": m.source,
        "importance_score": m.importance_score,
        "access_count": m.access_count,
        "tags": list(m.tags),
        "subject": m.subject,
        "predicate": m.predicate,
        "confidence": m.confidence,
        "decay_rate": m.decay_rate,
        "expires_at": m.expires_at,
        "last_accessed_at": m.last_accessed_at,
        "review_after": m.review_after,
        "last_reviewed_at": m.last_reviewed_at,
        "review_due": _review_due(m),
        "superseded_by": m.superseded_by,
        "source_episode_id": m.source_episode_id,
        "scope": m.scope,
        "workspace_id": m.workspace_id,
        "created_at": m.created_at,
        "updated_at": m.updated_at,
        "metadata": dict(m.metadata),
        "session_id": session_id,
        "session_title": presentation.session_label(session_id),
        **presentation.fields(m),
    }


def episode_payload(ep: Episode, context: PresentationContext | None = None) -> dict[str, Any]:
    return {
        "id": ep.id,
        "workspace_id": getattr(ep, "workspace_id", "default"),
        "session_id": ep.session_id,
        "summary": ep.summary,
        "goal": ep.goal,
        "outcome": ep.outcome.value,
        "source": ep.source.value,
        "started_at": ep.started_at,
        "ended_at": ep.ended_at,
        "action_nodes": list(ep.action_nodes),
        "entities": list(ep.entities),
        "tools_used": list(ep.tools_used),
        "linked_memory_ids": list(ep.linked_memory_ids),
        "tags": list(ep.tags),
        "importance_score": ep.importance_score,
        "access_count": ep.access_count,
        "metadata": dict(getattr(ep, "metadata", {})),
        **(context or PresentationContext(None, [])).fields(ep),
    }


def scratchpad_payload_from_entry(entry: ScratchpadEntry) -> dict[str, Any]:
    return {
        "user_id": entry.user_id,
        "workspace_id": entry.workspace_id,
        "updated_at": entry.updated_at,
        "content": entry.content,
        "active_projects": list(entry.active_projects),
        "current_focus": entry.current_focus,
        "open_questions": list(entry.open_questions),
        "next_steps": list(entry.next_steps),
    }


# ---- query param parsing ----------------------------------------------------


def _parse_optional_enum(raw: str | None, choices: set[str], field: str) -> str | None:
    if raw is None:
        return None
    if raw not in choices:
        raise WebUIMemoryError(f"invalid {field}: {raw!r}")
    return raw


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _time_order(value: str) -> float:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # Historical writer timestamps without an offset were stored in UTC.
        return parsed.replace(tzinfo=timezone.utc).timestamp() if parsed.tzinfo is None else parsed.timestamp()
    except (ValueError, OverflowError, OSError):
        return float("-inf")


# ---- read actions -----------------------------------------------------------


def list_memories_payload(
    services: MemoryServices,
    *,
    type: str | None = None,
    order: str = "created",
    limit: int | None = None,
    priority: str | None = None,
    origin: str | None = None,
    workspace: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    type_value = _parse_optional_enum(type, _VALID_MEMORY_TYPES, "type")
    priority_value = _parse_optional_enum(priority, _VALID_MEMORY_PRIORITIES, "priority")
    if order not in {"created", "updated", "importance"}:
        raise WebUIMemoryError("order must be 'created', 'updated' or 'importance'")
    rows, episodes, context = _read_presentation(services)
    payloads = [memory_payload(row, context) for row in rows]
    options = workspace_options(services, [*payloads, *[episode_payload(ep, context) for ep in episodes]])
    needle = (q or "").strip().casefold()
    filtered = [
        item for item in payloads
        if (not type_value or item["type"] == type_value)
        and (not priority_value or item["priority"] == priority_value)
        and (not needle or needle in " ".join([
            item["content"], item["subject"], item["predicate"], *item["tags"],
        ]).casefold())
    ]
    field = {"created": "created_at", "updated": "updated_at", "importance": "importance_score"}[order]
    filtered.sort(key=lambda item: (
        float(item[field]) if order == "importance" else _time_order(item[field]),
        _time_order(item["created_at"]), item["id"],
    ), reverse=True)
    return _filtered_result(filtered, options, origin=origin, workspace=workspace, limit=limit)


def search_memories_payload(
    services: MemoryServices,
    query: str,
    *,
    type: str | None = None,
    limit: int | None = None,
    priority: str | None = None,
    origin: str | None = None,
    workspace: str | None = None,
    order: str = "created",
) -> dict[str, Any]:
    if not query.strip():
        raise WebUIMemoryError("query must not be empty")
    return {
        **list_memories_payload(
            services, type=type, order=order, limit=limit, priority=priority,
            origin=origin, workspace=workspace, q=query,
        ),
        "query": query,
    }


def _semantic_workspace_ids(services: MemoryServices, workspace: str | None) -> tuple[str, ...] | None:
    if not workspace:
        return None
    allowed = {item["id"] for item in workspace_options(services, [])}
    if workspace not in allowed:
        raise WebUIMemoryError("invalid workspace")
    return (workspace,)


def semantic_recall_payload(
    services: MemoryServices, query: str, *, mode: str = "smart",
    type: str | None = None, workspace: str | None = None, limit: int = 10,
) -> dict[str, Any]:
    from threadkeep.memory.semantic_recall import recall_semantic
    if mode not in {"smart", "keyword", "basic"}:
        raise WebUIMemoryError("mode must be smart, keyword or basic")
    if type is not None and type not in _VALID_MEMORY_TYPES:
        raise WebUIMemoryError("invalid memory type")
    if not 1 <= limit <= 50:
        raise WebUIMemoryError("limit must be between 1 and 50")
    if not query.strip():
        raise WebUIMemoryError("q must be a non-empty string")
    rows = recall_semantic(
        services.database, query, mode=mode, limit=limit,
        workspace_ids=_semantic_workspace_ids(services, workspace),
        memory_type=type,
    )
    context = PresentationContext(services, [])
    items: list[dict[str, Any]] = []
    for memory, relevance in rows:
        item = memory_payload(memory, context)
        item["relevance"] = float(relevance)
        items.append(item)
    return {"items": items, "total": len(items), "query": query, "mode": mode}


def semantic_graph_payload(
    services: MemoryServices, *, workspace: str | None = None, limit: int = 100,
) -> dict[str, Any]:
    from threadkeep.memory.semantic_graph import list_graph
    if not 1 <= limit <= 100:
        raise WebUIMemoryError("limit must be between 1 and 100")
    items, edges, total = list_graph(
        services.database, workspace_ids=_semantic_workspace_ids(services, workspace), limit=limit,
    )
    context = PresentationContext(services, [])
    payloads = [memory_payload(item, context) for item in items]
    return {
        "items": payloads,
        "edges": edges,
        "total": total,
        "workspace_options": workspace_options(services, payloads),
    }


def semantic_related_payload(
    services: MemoryServices, *, id: str, workspace: str | None = None, limit: int = 50,
) -> dict[str, Any]:
    from threadkeep.memory.semantic_graph import list_related
    if not 1 <= limit <= 100:
        raise WebUIMemoryError("limit must be between 1 and 100")
    try:
        items, edges, total = list_related(
            services.database, id, workspace_ids=_semantic_workspace_ids(services, workspace), limit=limit,
        )
    except KeyError as exc:
        raise WebUIMemoryError("memory not found", status=404) from exc
    context = PresentationContext(services, [])
    return {
        "items": [memory_payload(item, context) for item in items],
        "edges": edges, "total": total,
    }


def semantic_entities_payload(
    services: MemoryServices, *, entity: str | None = None, workspace: str | None = None,
) -> dict[str, Any]:
    # Memory entities are explicit metadata, plus the structured subject field.
    from unicodedata import normalize

    workspace_ids = _semantic_workspace_ids(services, workspace)
    with services.database.connect() as conn:
        rows = list_memories(
            conn,
            workspace_ids=workspace_ids,
            include_inactive=False,
        )
    counts: dict[str, tuple[str, int]] = {}
    selected_items: list[Memory] = []

    def canonical(value: str) -> str:
        return normalize("NFKC", value).strip().casefold()

    selected = canonical(entity or "")
    for row in rows:
        raw: object = row.metadata.get("entities")
        values = cast(list[object], raw) if isinstance(raw, list) else []
        seen: set[str] = set()
        for value in (row.subject, *values):
            if not isinstance(value, str):
                continue
            name = normalize("NFKC", value).strip()
            key = name.casefold()
            if not key or key in seen:
                continue
            seen.add(key)
            label, count = counts.get(key, (name, 0))
            counts[key] = (label, count + 1)
        if selected in seen:
            selected_items.append(row)
    entities = [
        {"name": name, "count": count}
        for name, count in sorted(counts.values(), key=lambda item: (-item[1], canonical(item[0])))
    ]
    context = PresentationContext(services, [])
    return {"entities": entities, "items": [memory_payload(row, context) for row in selected_items]}


def _read_presentation(
    services: MemoryServices,
) -> tuple[list[Memory], list[Episode], PresentationContext]:
    with services.database.connect() as conn:
        rows = list_memories(conn)
        episodes = [ep for ep in list_episodes(conn) if episode_in_store(ep, services)]
    return rows, episodes, PresentationContext(services, episodes)


def _filtered_result(
    items: list[dict[str, Any]], options: list[dict[str, str]], *,
    origin: str | None, workspace: str | None, limit: int | None,
) -> dict[str, Any]:
    try:
        return filter_result(items, options=options, origin=origin, workspace=workspace, limit=limit)
    except WebUISettingsError as exc:
        raise WebUIMemoryError(exc.message, status=exc.status) from exc


def fetch_memory_payload(services: MemoryServices, memory_id: str) -> dict[str, Any]:
    with services.database.connect() as conn:
        row = get_memory(conn, memory_id)
    if row is None:
        raise WebUIMemoryError("memory not found", status=404)
    _, _, context = _read_presentation(services)
    return {"memory": memory_payload(row, context)}


def list_memories_by_session_payload(
    services: MemoryServices,
    *,
    session_id: str,
    limit: int = 20,
    workspace_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """本会话产出的记忆（按 ``provenance.session_id`` 反查 + 工作区可见性过滤）。

    工作台用它回答「这次对话攒下了什么记忆」——不依赖 episode 的
    ``linked_memory_ids``（那条链路历史上恒为空），且**必须**按可见集合过滤：
    按 id 直取（``fetch_memory``）不带可见性判定，会显示其他工作区的记忆。

    ``workspace_ids`` 由调用方按**会话作用域**给出（``memory_visibility_ids(
    session_memory_workspace_id(session))``）。不传则退回 ``services.workspace_id``——
    注意网关把记忆服务绑在 ``"default"``，而记忆行按会话的项目工作区打标，
    两者并不相等，工作台必须显式传会话作用域，否则看不到本会话的记忆。
    """
    visible = (
        tuple(workspace_ids)
        if workspace_ids is not None
        else memory_visibility_ids(services.workspace_id)
    )
    with services.database.connect() as conn:
        rows = list_memories_by_session(
            conn, session_id, workspace_ids=visible, limit=limit
        )
    _, _, context = _read_presentation(services)
    return {"items": [memory_payload(row, context) for row in rows]}


def list_episodes_payload(
    services: MemoryServices,
    *,
    session_id: str | None = None,
    limit: int | None = None,
    origin: str | None = None,
    workspace: str | None = None,
    q: str | None = None,
    order: str = "created",
) -> dict[str, Any]:
    if order not in {"created", "importance"}:
        raise WebUIMemoryError("order must be 'created' or 'importance'")
    memories, rows, context = _read_presentation(services)
    payloads = [episode_payload(row, context) for row in rows]
    options = workspace_options(services, [*payloads, *[memory_payload(m, context) for m in memories]])
    needle = (q or "").strip().casefold()
    filtered = [
        item for item in payloads
        if (not session_id or item["session_id"] == session_id)
        and (not needle or needle in " ".join([
            item["summary"], item["goal"], *item["tags"], *item["entities"], *item["tools_used"],
        ]).casefold())
    ]
    filtered.sort(key=lambda item: (
        float(item["importance_score"]) if order == "importance" else _time_order(item["started_at"]),
        _time_order(item["started_at"]), item["id"],
    ), reverse=True)
    return _filtered_result(filtered, options, origin=origin, workspace=workspace, limit=limit)


def fetch_episode_payload(services: MemoryServices, episode_id: str) -> dict[str, Any]:
    with services.database.connect() as conn:
        row = get_episode(conn, episode_id)
    if row is None or not episode_in_store(row, services):
        raise WebUIMemoryError("episode not found", status=404)
    return {"episode": episode_payload(row, PresentationContext(services, [row]))}


def scratchpad_payload(
    services: MemoryServices,
    *,
    user_id: str = _DEFAULT_USER_ID,
) -> dict[str, Any]:
    with services.database.connect() as conn:
        row = get_scratchpad(conn, user_id, services.workspace_id)
    if row is None:
        return {"scratchpad": None}
    return {"scratchpad": scratchpad_payload_from_entry(row)}


# ---- MEMORY.md derived-state helpers ----------------------------------------


def _get_last_refresh_at(workspace_id: str) -> str | None:
    """从 MemoryLifecycle._last_refresh_iso 读取上次刷新时间（ISO8601 UTC）。"""
    from threadkeep.memory.lifecycle import MemoryLifecycle

    return MemoryLifecycle._last_refresh_iso.get(workspace_id)


def _get_last_refresh_trigger(workspace_id: str) -> str | None:
    from threadkeep.memory.lifecycle import MemoryLifecycle

    return MemoryLifecycle._last_refresh_trigger.get(workspace_id)


def _current_memory_md_chars(workspace_id: str) -> int:
    """MEMORY.md 当前字符数，不存在返回 0。"""
    from threadkeep.memory.lifecycle import MemoryLifecycle

    inst = MemoryLifecycle._instances.get(workspace_id)
    if inst is None or not inst.memory_file.exists():
        return 0
    try:
        return inst.memory_file.stat().st_size
    except OSError:
        return 0


def _read_memory_md_content(workspace_id: str) -> str | None:
    """读取 MEMORY.md 文件内容，不存在返回 None。"""
    from threadkeep.memory.lifecycle import MemoryLifecycle

    inst = MemoryLifecycle._instances.get(workspace_id)
    if inst is None or not inst.memory_file.exists():
        return None
    try:
        return inst.memory_file.read_text(encoding="utf-8")
    except OSError:
        return None


def get_memory_md_content(services: MemoryServices) -> dict[str, Any]:
    """读取 MEMORY.md 内容，用于前端 Modal 展示。

    ``draft`` / ``draft_exists`` 两个字段随 draft 机制一并移除（P1）：Dream 不再
    产出草稿文件，保留这两个键只会让前端继续渲染一个永远为空的「草稿」区块。
    """
    workspace_id = services.workspace_id
    memory_md = _read_memory_md_content(workspace_id)
    return {
        "memory_md": memory_md,
        "memory_md_exists": memory_md is not None,
    }


def stats_payload(
    services: MemoryServices,
    *,
    vector_runtime: Any = None,
) -> dict[str, Any]:
    """Aggregate counts by memory type + 向量层状态（spec §5.4）。

    向量状态必须可见：openakita 把它完全藏在 UI 之外，降级时用户零感知
    （调研文档 §8.2 的反面教材）。``vector_runtime`` 是 ``VectorStore`` 或
    ``None``；未显式传参时 fallback 到进程级 ``get_active_store()``（与 WU-08
    写路径钩子同构，规避逐层透传）。传 ``None`` 时新字段仍全部存在，只是显示
    为不可用——**字段集恒定**，避免前端做存在性判断。
    """
    if vector_runtime is None:
        vector_runtime = get_active_store()

    counters: dict[str, int] = {t.value: 0 for t in MemoryType}
    total = 0
    with services.database.connect() as conn:
        rows = list_memories(conn)
    for r in rows:
        counters[r.type.value] = counters.get(r.type.value, 0) + 1
        total += 1

    if vector_runtime is None:
        return {
            "total": total,
            "by_type": counters,
            "search_backend": "fts5",
            "vector_available": False,
            "vector_state": "disabled",
            "vector_count": 0,
            "vector_model": "",
            "vector_dimensions": 0,
            "vector_error": None,
            "memory_md": {
                "last_refresh_at": _get_last_refresh_at(services.workspace_id),
                "last_refresh_trigger": _get_last_refresh_trigger(services.workspace_id),
                "current_chars": _current_memory_md_chars(services.workspace_id),
                "max_chars": 1500,
                # 上次整理（替代原 draft 字段）：时间 + 增删条数，数据来自审计表。
                "last_consolidation": _last_consolidation(services),
                # P2：每日全库盘账（去重/衰减/归档）的最近一次结果。
                "last_daily_consolidation": _last_daily_consolidation(services),
            },
        }

    # 兼容测试替身（提供 vector_state / search_backend）与生产 VectorStore
    # （只有 state、无 search_backend）：优先读专有字段，缺失时回退。
    state = str(
        getattr(vector_runtime, "vector_state", None)
        or getattr(vector_runtime, "state", "")
        or "unknown"
    )
    return {
        "total": total,
        "by_type": counters,
        "search_backend": str(getattr(vector_runtime, "search_backend", None) or "chromadb"),
        "vector_available": state == "ready",
        "vector_state": state,
        "vector_count": int(getattr(vector_runtime, "count", lambda: 0)()),
        "vector_model": str(getattr(vector_runtime, "model_name", "")),
        "vector_dimensions": int(getattr(vector_runtime, "dimensions", 0)),
        "vector_error": getattr(vector_runtime, "error", None),
        "memory_md": {
            "last_refresh_at": _get_last_refresh_at(services.workspace_id),
            "last_refresh_trigger": _get_last_refresh_trigger(services.workspace_id),
            "current_chars": _current_memory_md_chars(services.workspace_id),
            "max_chars": 1500,
            # 上次整理（替代原 draft 字段）：时间 + 增删条数，数据来自审计表。
            "last_consolidation": _last_consolidation(services),
            # P2：每日全库盘账（去重/衰减/归档）的最近一次结果。
            "last_daily_consolidation": _last_daily_consolidation(services),
        },
    }


def _last_consolidation(services: MemoryServices) -> dict[str, Any] | None:
    """最近一次 Dream 整理的摘要；从未整理过返回 None。

    字段集恒定（``None`` 时各键仍存在但取空值），前端不必做存在性判断。
    """
    from threadkeep.memory.dream_audit import list_recent_runs

    runs = list_recent_runs(services.database, services.workspace_id, limit=1)
    if not runs:
        return None
    run = runs[0]
    return {
        "run_id": run.get("run_id", ""),
        "trigger": run.get("trigger", ""),
        "status": run.get("status", ""),
        "started_at": run.get("started_at", ""),
        "finished_at": run.get("finished_at", ""),
        "added": int(run.get("added", 0) or 0),
        "updated": int(run.get("updated", 0) or 0),
        "deleted": int(run.get("deleted", 0) or 0),
        "skipped": int(run.get("skipped", 0) or 0),
        "error": run.get("error", ""),
    }


def list_memory_changes(
    services: MemoryServices,
    *,
    action: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """逐条记忆变更流水（memory_change_log），供「审查」页展示「有迹可循」。"""
    limit = max(1, min(int(limit), 500))
    if action is not None and action not in {"merge", "archive", "delete"}:
        raise WebUIMemoryError("invalid action")
    sql = (
        "SELECT id, run_id, action, memory_id, canonical_id, summary, detail, "
        "source, created_at FROM memory_change_log WHERE workspace_id = ?"
    )
    params: list[Any] = [services.workspace_id]
    if action:
        sql += " AND action = ?"
        params.append(action)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(limit)
    with services.database.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    items = [
        {
            "id": int(r["id"]),
            "run_id": r["run_id"],
            "action": r["action"],
            "memory_id": r["memory_id"],
            "canonical_id": r["canonical_id"],
            "summary": r["summary"],
            "detail": r["detail"],
            "source": r["source"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    return {"items": items, "total": len(items)}


def _last_daily_consolidation(services: MemoryServices) -> dict[str, Any] | None:
    """最近一次每日盘账（去重/衰减/归档）的摘要；从未跑过返回 None。"""
    from threadkeep.memory.decay import list_recent_runs

    runs = list_recent_runs(services.database, services.workspace_id, limit=1)
    if not runs:
        return None
    run = runs[0]
    return {
        "run_id": run.get("run_id", ""),
        "trigger": run.get("trigger", ""),
        "status": run.get("status", ""),
        "dry_run": bool(run.get("dry_run", 0)),
        "started_at": run.get("started_at", ""),
        "finished_at": run.get("finished_at", ""),
        "processed": int(run.get("processed", 0) or 0),
        "merged": int(run.get("merged", 0) or 0),
        "decayed": int(run.get("decayed", 0) or 0),
        "archived": int(run.get("archived", 0) or 0),
        "semantic_dedup": run.get("semantic_dedup", ""),
        "error": run.get("error", ""),
    }


def _vector_not_ready_reason(vector_runtime: Any) -> str:
    """向量 store 未就绪时返回原因串；就绪或测试替身（无 state 属性）返回 ``""``。"""
    state = getattr(vector_runtime, "state", None) or getattr(
        vector_runtime, "vector_state", None
    )
    if state is None or str(state) == "ready":
        return ""
    return f"vector not ready: {state}"


def reindex_vector(
    services: MemoryServices,
    *,
    indexer: Any = None,
    vector_runtime: Any = None,
) -> dict[str, Any]:
    """全量重建向量索引（spec §5.4）。

    ``sync_from_sqlite`` 本身就是双向修复（补 missing + 删 stale），因此「重建」
    与「同步」在实现上是同一操作；差别只在**语义契约**：``reindex`` 承诺
    「调用后索引与 SQLite 一致」，``sync`` 承诺「增量对账」。保留两个端点是为了
    让运维意图显式，且 openakita **没有**任何手动重建入口（调研文档 §9 末）。

    未显式传 ``indexer`` / ``vector_runtime`` 时 fallback 到进程级单例
    （``get_active_indexer`` / ``get_active_store``）。向量未启用时两者皆
    ``None``，端点返回明确的不可用信号而非 500。
    """
    if indexer is None:
        indexer = get_active_indexer()
    if vector_runtime is None:
        vector_runtime = get_active_store()
    if indexer is None:
        return {"available": False, "indexed": 0, "deleted": 0, "error": "vector disabled"}
    not_ready = _vector_not_ready_reason(vector_runtime)
    if not_ready:
        # store 未就绪时 list_ids 返 []、upsert 静默返 False → 会报「0 改动」的
        # **假成功**；用户无法区分「已一致」与「向量挂了」。显式报不可用。
        return {"available": False, "indexed": 0, "deleted": 0, "error": not_ready}
    result = indexer.sync_from_sqlite()
    return {
        "available": True,
        "indexed": int(result.get("indexed", 0)),
        "deleted": int(result.get("deleted", 0)),
        "error": result.get("error", ""),
        "vector_count": int(getattr(vector_runtime, "count", lambda: 0)()),
    }


def sync_vector(
    services: MemoryServices,
    *,
    indexer: Any = None,
    vector_runtime: Any = None,
) -> dict[str, Any]:
    """增量对账（补 missing + 删 stale），不重建。

    未显式传 ``indexer`` 时 fallback 到 ``get_active_indexer()``；未启用向量时
    返回明确的不可用信号而非 500。
    """
    if indexer is None:
        indexer = get_active_indexer()
    if vector_runtime is None:
        vector_runtime = get_active_store()
    if indexer is None:
        return {"available": False, "indexed": 0, "deleted": 0, "error": "vector disabled"}
    not_ready = _vector_not_ready_reason(vector_runtime)
    if not_ready:
        return {"available": False, "indexed": 0, "deleted": 0, "error": not_ready}
    result = indexer.sync_from_sqlite()
    return {
        "available": True,
        "indexed": int(result.get("indexed", 0)),
        "deleted": int(result.get("deleted", 0)),
        "error": result.get("error", ""),
    }


# ---- write action hooks ------------------------------------------------------


def _refresh_memory_md_after_mutation(
    workspace_id: str, services: "MemoryServices"
) -> None:
    """在 SQLite 写操作后触发两个派生文件（同步调用）。

    ``MEMORY.md``（核心视图）与 ``USER.md``（用户画像）都是记忆库的投影，
    同一次 mutation 必须一起刷新——否则「删掉一条记忆、文件里还剩一行」的
    幽灵状态会出现在另一个文件上。

    派生失败只记日志，不抛给 mutation 调用方。
    """
    try:
        from threadkeep.memory.lifecycle import MemoryLifecycle

        lifecycle = MemoryLifecycle.for_workspace(workspace_id, services)
        lifecycle.refresh_memory_md_sync(workspace_id)
        lifecycle.refresh_user_md_sync(workspace_id, trigger="mutation")
    except Exception as e:
        _logger = logging.getLogger(__name__)
        _logger.warning("[MemoryLifecycle] refresh derived md failed after mutation: %s", e)


# ---- write actions -----------------------------------------------------------


def create_memory(
    services: MemoryServices,
    *,
    content: str,
    type: str = "fact",
    priority: str = "long_term",
    importance_score: float = 0.5,
    tags: list[str] | None = None,
    subject: str = "",
    predicate: str = "",
    metadata: dict[str, Any] | None = None,
    workspace: str | None = None,
) -> dict[str, Any]:
    if not (isinstance(content, str) and content.strip()):
        raise WebUIMemoryError("content must be a non-empty string")
    if type not in _VALID_MEMORY_TYPES:
        raise WebUIMemoryError(f"invalid type: {type!r}")
    if priority not in _VALID_MEMORY_PRIORITIES:
        raise WebUIMemoryError(f"invalid priority: {priority!r}")
    if not (0.0 <= float(importance_score) <= 1.0):
        raise WebUIMemoryError("importance_score must be in [0, 1]")
    if workspace in (None, "", "unassigned", "default"):
        row_workspace_id = "default"
        selected_workspaces: list[dict[str, str]] = []
    else:
        memories, episodes, context = _read_presentation(services)
        options = workspace_options(services, [
            *[memory_payload(item, context) for item in memories],
            *[episode_payload(item, context) for item in episodes],
        ])
        selected_workspaces = [option for option in options if option["id"] == workspace]
        if not selected_workspaces:
            raise WebUIMemoryError("invalid workspace")
        row_workspace_id = workspace
    saved_metadata = dict(metadata or {})
    saved_metadata["provenance"] = {
        "generation_method": "manual", "trigger_mode": "manual", "trigger_reason": "manual",
        "workspaces": selected_workspaces, "store_workspace_id": services.workspace_id,
    }
    memory_id = str(uuid.uuid4())
    now = _now_iso()
    memory = Memory(
        id=memory_id,
        content=content.strip(),
        type=MemoryType(type),
        priority=MemoryPriority(priority),
        importance_score=float(importance_score),
        tags=list(tags or []),
        subject=subject,
        predicate=predicate,
        metadata=saved_metadata,
        source="manual",
        workspace_id=row_workspace_id,
        created_at=now,
        updated_at=now,
    )
    try:
        with services.database.connect() as conn:
            add_memory(conn, memory)
    except Exception:
        logger.exception("create_memory failed: id={}", memory_id)
        raise WebUIMemoryError("failed to persist memory", status=500)
    # 向量挂钩：SQLite 落库成功（try 块之后）才 best-effort 索引
    index_memory_best_effort(memory)
    # 🆕 WU-3: 触发 MEMORY.md 派生
    _refresh_memory_md_after_mutation(services.workspace_id, services)
    return {"memory": memory_payload(memory)}


def fetch_and_index(services: MemoryServices, memory_id: str) -> Memory:
    """回读权威行并 best-effort 同步向量索引。

    更新走 repository 后必须回读，因为 ``_repo_update_memory`` 只吃 kwargs、
    不返回新行；同时保证索引里存的是**落库后**的内容。
    """
    with services.database.connect() as conn:
        row = get_memory(conn, memory_id)
    if row is None:
        raise WebUIMemoryError("memory not found", status=404)
    index_memory_best_effort(row)
    return row


def update_memory(
    services: MemoryServices,
    memory_id: str,
    *,
    content: str | None = None,
    type: str | None = None,
    priority: str | None = None,
    importance_score: float | None = None,
    tags: list[str] | None = None,
    subject: str | None = None,
    predicate: str | None = None,
    metadata: dict[str, Any] | None = None,
    workspace: str | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if content is not None:
        if not content.strip():
            raise WebUIMemoryError("content must be a non-empty string")
        kwargs["content"] = content.strip()
    if type is not None:
        if type not in _VALID_MEMORY_TYPES:
            raise WebUIMemoryError(f"invalid type: {type!r}")
        kwargs["type"] = MemoryType(type)
    if priority is not None:
        if priority not in _VALID_MEMORY_PRIORITIES:
            raise WebUIMemoryError(f"invalid priority: {priority!r}")
        kwargs["priority"] = MemoryPriority(priority)
    if importance_score is not None:
        if not (0.0 <= float(importance_score) <= 1.0):
            raise WebUIMemoryError("importance_score must be in [0, 1]")
        kwargs["importance_score"] = float(importance_score)
    if tags is not None:
        kwargs["tags"] = list(tags)
    if subject is not None:
        kwargs["subject"] = subject
    if predicate is not None:
        kwargs["predicate"] = predicate
    options: list[dict[str, str]] = []
    if workspace not in (None, "", "unassigned", "default"):
        memories, episodes, context = _read_presentation(services)
        options = workspace_options(services, [
            *[memory_payload(item, context) for item in memories],
            *[episode_payload(item, context) for item in episodes],
        ])
    try:
        with services.database.connect() as conn:
            existing = get_memory(conn, memory_id)
            if existing is None:
                raise WebUIMemoryError("memory not found", status=404)
            if metadata is not None:
                merged_metadata = {**existing.metadata, **metadata}
                # 普通元数据编辑不能覆盖原始生成来源。
                if "provenance" in existing.metadata:
                    merged_metadata["provenance"] = existing.metadata["provenance"]
                else:
                    merged_metadata.pop("provenance", None)
                kwargs["metadata"] = merged_metadata
            if workspace is not None:
                if workspace in ("", "unassigned", "default"):
                    new_workspace_id = "default"
                    new_workspaces: list[dict[str, str]] = []
                else:
                    new_workspaces = [option for option in options if option["id"] == workspace]
                    if not new_workspaces:
                        raise WebUIMemoryError("invalid workspace")
                    new_workspace_id = workspace
                merged_metadata = dict(kwargs.get("metadata", existing.metadata))
                existing_provenance = existing.metadata.get("provenance")
                provenance = (
                    dict(cast(dict[str, Any], existing_provenance))
                    if isinstance(existing_provenance, dict) else {}
                )
                provenance["workspaces"] = new_workspaces
                merged_metadata["provenance"] = provenance
                kwargs["workspace_id"] = new_workspace_id
                kwargs["metadata"] = merged_metadata
            _repo_update_memory(conn, memory_id, **kwargs)
    except KeyError:
        raise WebUIMemoryError("memory not found", status=404)
    updated = fetch_and_index(services, memory_id)
    # 🆕 WU-3: 触发 MEMORY.md 派生
    _refresh_memory_md_after_mutation(services.workspace_id, services)
    _, _, context = _read_presentation(services)
    return {"memory": memory_payload(updated, context)}


def mark_memory_reviewed(services: MemoryServices, memory_id: str) -> dict[str, Any]:
    """复核一条记忆：重置 ``last_reviewed_at`` 并把复核期排到下一个周期。"""
    from threadkeep.memory.decay import mark_reviewed

    with services.database.connect() as conn:
        existing = get_memory(conn, memory_id)
        if existing is None:
            raise WebUIMemoryError("memory not found", status=404)
        if not mark_reviewed(conn, memory_id):
            raise WebUIMemoryError("memory not found", status=404)
        updated = get_memory(conn, memory_id)
    assert updated is not None
    # 复核会重置留存起点，派生文件里的排序可能变化；与写路径保持同一口径。
    _refresh_memory_md_after_mutation(services.workspace_id, services)
    return {"memory": memory_payload(updated), "ok": True}


def restore_memory(services: MemoryServices, memory_id: str) -> dict[str, Any]:
    """把一条已归档的记忆恢复为有效状态。

    与 ``mark_memory_reviewed`` 的区别：后者只重排周期，对 ``expires_at`` 已
    拨到过去的行无效——那种行检索不到，点「复核」也救不回来。恢复是归档的
    逆操作，会清空 ``expires_at`` 并重新排期。
    """
    from threadkeep.memory.decay import restore_archived

    with services.database.connect() as conn:
        existing = get_memory(conn, memory_id)
        if existing is None:
            raise WebUIMemoryError("memory not found", status=404)
        if not restore_archived(conn, memory_id):
            raise WebUIMemoryError("memory not found", status=404)
        updated = get_memory(conn, memory_id)
    assert updated is not None
    # 恢复 = 重新出现在召回与投影里，向量索引与派生文件都要跟上。
    index_memory_best_effort(updated)
    _refresh_memory_md_after_mutation(services.workspace_id, services)
    return {"memory": memory_payload(updated), "ok": True}


def delete_memory(services: MemoryServices, memory_id: str) -> dict[str, Any]:
    with services.database.connect() as conn:
        existing = get_memory(conn, memory_id)
        if existing is None:
            raise WebUIMemoryError("memory not found", status=404)
        from threadkeep.memory.repository import log_memory_deleted

        log_memory_deleted(
            conn, existing, source="manual_delete",
            workspace_id=services.workspace_id,
        )
        _repo_delete_memory(conn, memory_id)
    # 向量挂钩：SQLite 删除成功后 best-effort 移除索引
    remove_memory_best_effort(memory_id)
    # 🆕 WU-3: 触发 MEMORY.md 派生
    _refresh_memory_md_after_mutation(services.workspace_id, services)
    return {"ok": True}


def update_episode(
    services: MemoryServices,
    episode_id: str,
    *,
    summary: str | None = None,
    goal: str | None = None,
    tags: list[str] | None = None,
    importance_score: float | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if summary is not None:
        kwargs["summary"] = summary
    if goal is not None:
        kwargs["goal"] = goal
    if tags is not None:
        kwargs["tags"] = list(tags)
    if importance_score is not None:
        kwargs["importance_score"] = float(importance_score)
    try:
        with services.database.connect() as conn:
            existing = get_episode(conn, episode_id)
            if existing is None or not episode_in_store(existing, services):
                raise WebUIMemoryError("episode not found", status=404)
            _repo_update_episode(conn, episode_id, **kwargs)
    except KeyError:
        raise WebUIMemoryError("episode not found", status=404)
    return fetch_episode_payload(services, episode_id)


def delete_episode(services: MemoryServices, episode_id: str) -> dict[str, Any]:
    try:
        with services.database.connect() as conn:
            existing = get_episode(conn, episode_id)
            if existing is None or not episode_in_store(existing, services):
                raise WebUIMemoryError("episode not found", status=404)
            _repo_delete_episode(conn, episode_id)
    except KeyError:
        raise WebUIMemoryError("episode not found", status=404)
    return {"ok": True}


def refresh_memory_md(services: "MemoryServices") -> dict[str, Any]:
    """手动触发两个派生文件从 SQLite 重建。

    返回形状与旧版兼容：``status`` / ``chars`` 仍是 MEMORY.md 的结果，
    USER.md 的结果挂在 ``user_md`` 下。供 WebUI mutation 与身份重载调用。
    """
    from threadkeep.memory.lifecycle import MemoryLifecycle

    lifecycle = MemoryLifecycle.for_workspace(services.workspace_id, services)
    result = lifecycle.refresh_derived_sync(services.workspace_id, trigger="manual")
    payload = dict(result.get("memory_md") or {})
    payload["user_md"] = result.get("user_md")
    return payload


def save_scratchpad(
    services: MemoryServices,
    *,
    user_id: str = _DEFAULT_USER_ID,
    content: str = "",
    active_projects: list[str] | None = None,
    current_focus: str = "",
    open_questions: list[str] | None = None,
    next_steps: list[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(content, str):
        raise WebUIMemoryError("content must be a string")
    entry = ScratchpadEntry(
        user_id=user_id,
        workspace_id=services.workspace_id,
        updated_at=_now_iso(),
        content=content,
        active_projects=list(active_projects or []),
        current_focus=current_focus,
        open_questions=list(open_questions or []),
        next_steps=list(next_steps or []),
    )
    with services.database.connect() as conn:
        upsert_scratchpad(conn, entry)
    return {"scratchpad": scratchpad_payload_from_entry(entry)}


# ---------- 运行时记忆（热记忆） ----------


def runtime_memory_payload(row: RuntimeMemoryEntry) -> dict[str, Any]:
    """单条运行时记忆的线上格式。"""
    return {
        "id": row.id,
        "target": row.target.value,
        "content": row.content,
        "importance": row.importance.value,
        "workspace_id": row.workspace_id,
        "branches": list(row.branches),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _workspace_label(conn: Any, workspace_id: str) -> str:
    """尽量给工作区一个人类可读的名字，取不到就退回短 id。"""
    import json as _json

    if workspace_id == "default":
        return "默认工作区"
    try:
        rows = conn.execute(
            "SELECT provenance FROM memories WHERE workspace_id = ? LIMIT 20",
            (workspace_id,),
        ).fetchall()
    except Exception:  # noqa: BLE001 - 名字只是展示，失败不该打断列表
        rows = []
    for row in rows:
        try:
            payload = _json.loads(row[0] or "{}")
        except (TypeError, ValueError):
            continue
        for snapshot in (payload.get("workspaces") or []):
            if isinstance(snapshot, dict) and snapshot.get("id") == workspace_id:
                name = snapshot.get("name")
                if isinstance(name, str) and name.strip():
                    return name.strip()
    return None


def _workspace_name(conn: Any, workspace_id: str) -> str | None:
    """能叫出名字就返回名字，否则 None。"""
    if workspace_id == "default":
        return "默认工作区"
    label = _workspace_label(conn, workspace_id)
    return label if isinstance(label, str) and label else None


def _runtime_workspaces(conn: Any, services: Any = None) -> list[dict[str, str]]:
    """选择器选项：默认工作区在前，其余按名字排序。"""
    from threadkeep.memory.repository import known_workspace_ids

    # 有运行时条目的工作区一定列出（哪怕暂时叫不出名字）。
    try:
        rows = conn.execute(
            "SELECT DISTINCT workspace_id FROM runtime_memory WHERE target = 'memory'"
        ).fetchall()
    except Exception:  # noqa: BLE001 - 旧库尚未建表时只列已知工作区
        rows = []
    with_entries = {str(row[0]) for row in rows if row[0]}
    # 只有记忆表里出现过、又说不出来源的哈希 id 不进下拉（选中它没有意义，
    # 也分不清是哪个项目）。
    named = {wid for wid in known_workspace_ids(conn) if _workspace_name(conn, wid)}
    known = {"default"} | with_entries | named
    options = [
        {
            "id": workspace_id,
            "name": _workspace_name(conn, workspace_id) or f"工作区 {workspace_id[:8]}",
        }
        for workspace_id in known
    ]
    # 项目目录来自 WebUI 登记的项目（会话里选过的项目）：刚建、还没写过记忆的
    # 项目也要能选到，否则下拉里只剩「默认工作区」。
    provider = getattr(services, "project_scopes", None)
    if callable(provider):
        try:
            by_id = {item["id"]: item for item in options}
            for scope in provider() or []:
                scope_id = str(scope.get("id") or "").strip()
                if not scope_id:
                    continue
                name = str(scope.get("name") or "").strip() or f"工作区 {scope_id[:8]}"
                existing = by_id.get(scope_id)
                if existing is None:
                    item = {"id": scope_id, "name": name}
                    options.append(item)
                    by_id[scope_id] = item
                else:
                    # 项目名优先于「工作区 <短id>」这类兜底名：同一个工作区可能
                    # 先从记忆表反推出兜底名，再由项目登记补上真名。
                    existing["name"] = name
        except Exception:  # noqa: BLE001 - 目录只是展示，失败不该打断列表
            pass
    return [item for item in options if item["id"] == "default"] + sorted(
        (item for item in options if item["id"] != "default"),
        key=lambda item: item["name"],
    )


def _resolve_workspace(conn: Any, workspace_id: str | None, services: Any = None) -> str | None:
    """校验选择器传来的工作区键，未知键直接拒绝。"""
    if workspace_id is None or workspace_id == "":
        return None
    allowed = {item["id"] for item in _runtime_workspaces(conn, services)}
    if workspace_id not in allowed:
        raise ValueError(f"工作区 {workspace_id} 未登记，无法读取它的运行时记忆")
    return workspace_id


def _validate_workspace_key(workspace_id: str) -> str:
    """写入侧只校验键格式：新工作区的第一条规则必须先写得进去。"""
    import re as _re

    value = workspace_id.strip()
    if not _re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError(f"工作区键 {workspace_id!r} 不合法")
    return value


def runtime_memory_list_payload(
    services: MemoryServices, *, target: str = "memory", workspace_id: str | None = None
) -> dict[str, Any]:
    """列出一个 target 的条目与容量。

    画像全局可见；工作规则取选定工作区（缺省为当前工作区），并提供选择器选项。
    """
    from threadkeep.memory.repository import list_runtime_memory
    from threadkeep.memory.runtime import LIMITS_BYTES

    if target not in LIMITS_BYTES:
        raise ValueError("target 必须是 user 或 memory")
    with services.database.connect() as conn:
        resolved = _resolve_workspace(conn, workspace_id, services)
        scope_id = services.workspace_id if resolved is None else resolved
        scope = ("default",) if target == "user" else (scope_id,)
        rows = list_runtime_memory(conn, target=target, workspace_ids=scope)
        workspaces = _runtime_workspaces(conn, services)
    used = sum(len(row.content.encode("utf-8")) for row in rows)
    if rows:
        used += len("§".encode("utf-8")) * (len(rows) - 1)
    return {
        "target": target,
        "workspace_id": scope_id if target == "memory" else "default",
        "workspaces": workspaces,
        "items": [runtime_memory_payload(row) for row in rows],
        "usage": {"used": used, "limit": LIMITS_BYTES[target]},
    }


def runtime_memory_for_session_payload(
    services: MemoryServices,
    *,
    workspace_ids: Sequence[str],
    branch: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """工作台用：按会话作用域投影运行时记忆（只读，不改修订号）。"""
    from threadkeep.memory.runtime import project_runtime_memory

    with services.database.connect() as conn:
        profile = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None
        )
        rules = project_runtime_memory(
            conn, target="memory", workspace_ids=tuple(workspace_ids), branch=branch
        )
    return {
        "profile": [runtime_memory_payload(row) for row in profile[-limit:]],
        "rules": [runtime_memory_payload(row) for row in rules[-limit:]],
        "counts": {"profile": len(profile), "rules": len(rules)},
    }


def runtime_memory_upsert_payload(
    services: MemoryServices,
    *,
    action: str,
    target: str,
    content: str | None = None,
    old_text: str | None = None,
    importance: str | None = None,
    branches: list[str] | None = None,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """新增 / 替换条目；回执与 Agent 工具完全一致。"""
    from threadkeep.memory.runtime import RuntimeMemoryError, apply_runtime_mutation

    request: dict[str, Any] = {"action": action}
    if content is not None:
        request["content"] = content
    if old_text is not None:
        request["old_text"] = old_text
    if importance is not None:
        request["importance"] = importance
    try:
        scope_id = services.workspace_id
        if workspace_id is not None and workspace_id != "":
            scope_id = _validate_workspace_key(workspace_id)
        with services.database.connect() as conn:
            return apply_runtime_mutation(
                conn,
                request,
                target=target,
                workspace_id=scope_id,
                branches=branches,
            )
    except RuntimeMemoryError as exc:
        message = str(exc)
        capacity = "容量" in message or "超出容量" in message
        raise WebUISettingsError(
            message,
            status=409 if capacity else 400,
            code="RUNTIME_MEMORY_CAPACITY_EXCEEDED" if capacity else "RUNTIME_MEMORY_INVALID",
        ) from exc


def runtime_memory_delete_payload(services: MemoryServices, *, id: str) -> dict[str, Any]:
    """按稳定 ID 删除；页面与工具的删除语义一致。"""
    from threadkeep.memory.repository import delete_runtime_memory

    entry_id = (id or "").strip()
    if not entry_id:
        raise ValueError("id 不能为空")
    with services.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id FROM runtime_memory WHERE id = ?", (entry_id,)
        ).fetchone()
        if existing is None:
            raise ValueError(f"运行时记忆 {entry_id} 不存在")
        delete_runtime_memory(conn, entry_id)
    return {"deleted": entry_id}
