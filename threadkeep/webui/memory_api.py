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
from pathlib import Path
from typing import Any, cast

from loguru import logger

from threadkeep.memory.models import (
    Episode,
    EpisodeOutcome,
    Memory,
    MemoryPriority,
    MemorySpace,
    MemoryType,
    ScratchpadEntry,
)
from threadkeep.memory.provenance import memory_visibility_ids
from threadkeep.memory.repository import (
    add_memory,
    add_memory_space,
    count_memories_by_space,
    default_space_id,
    ensure_default_space,
    get_episode,
    get_memory,
    get_memory_space,
    get_scratchpad,
    known_workspace_ids,
    list_episodes,
    list_memories,
    list_memories_by_session,
    list_memory_spaces,
    update_memory_space,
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
        "superseded_by": m.superseded_by,
        "source_episode_id": m.source_episode_id,
        "scope": m.scope,
        "workspace_id": m.workspace_id,
        "space_id": m.space_id,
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
    space: str | None = None,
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
        and (not space or item["space_id"] == space)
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
    space: str | None = None,
    order: str = "created",
) -> dict[str, Any]:
    if not query.strip():
        raise WebUIMemoryError("query must not be empty")
    return {
        **list_memories_payload(
            services, type=type, order=order, limit=limit, priority=priority,
            origin=origin, workspace=workspace, space=space, q=query,
        ),
        "query": query,
    }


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
    space: str | None = None,
) -> dict[str, Any]:
    if not (isinstance(content, str) and content.strip()):
        raise WebUIMemoryError("content must be a non-empty string")
    if type not in _VALID_MEMORY_TYPES:
        raise WebUIMemoryError(f"invalid type: {type!r}")
    if priority not in _VALID_MEMORY_PRIORITIES:
        raise WebUIMemoryError(f"invalid priority: {priority!r}")
    if not (0.0 <= float(importance_score) <= 1.0):
        raise WebUIMemoryError("importance_score must be in [0, 1]")
    memories, episodes, context = _read_presentation(services)
    options = workspace_options(services, [
        *[memory_payload(item, context) for item in memories],
        *[episode_payload(item, context) for item in episodes],
    ])
    with services.database.connect() as conn:
        known = known_workspace_ids(conn)
    if workspace in (None, "", "unassigned", "default"):
        row_workspace_id = "default"
        selected_workspaces: list[dict[str, str]] = []
    elif workspace in known:
        row_workspace_id = workspace
        selected_workspaces = [option for option in options if option["id"] == workspace]
    else:
        raise WebUIMemoryError("invalid workspace")
    # 选中空间时以空间归属为准：用户只选空间、不选工作区，不应落到 default 工作区。
    target_space = _resolve_space(services, space=space)
    if target_space is not None:
        if workspace not in (None, "", "unassigned", "default") and (
            target_space.workspace_id != row_workspace_id
        ):
            raise WebUIMemoryError("space not found", status=404)
        row_workspace_id = target_space.workspace_id
        row_space_id = target_space.id
        if not selected_workspaces:
            selected_workspaces = [
                option for option in options if option["id"] == row_workspace_id
            ]
    else:
        row_space_id = _resolve_space_id(services, space=None, workspace_id=row_workspace_id)
    saved_metadata = dict(metadata or {})
    if row_space_id != default_space_id(row_workspace_id):
        # 记忆空间承载长期条目：不参与每轮热投影，只经召回进入上下文。
        saved_metadata["hot_member"] = False
    saved_metadata["provenance"] = {
        "generation_method": "manual", "trigger_mode": "manual", "trigger_reason": "manual",
        "workspaces": selected_workspaces, "store_workspace_id": services.workspace_id,
        "space_id": row_space_id,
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
        space_id=row_space_id,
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
                known = known_workspace_ids(conn)
                if workspace in ("", "unassigned", "default"):
                    new_workspace_id = "default"
                    new_workspaces: list[dict[str, str]] = []
                elif workspace in known:
                    new_workspace_id = workspace
                    new_workspaces = [option for option in options if option["id"] == workspace]
                else:
                    raise WebUIMemoryError("invalid workspace")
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


def delete_memory(services: MemoryServices, memory_id: str) -> dict[str, Any]:
    with services.database.connect() as conn:
        existing = get_memory(conn, memory_id)
        if existing is None:
            raise WebUIMemoryError("memory not found", status=404)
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


# ---- memory spaces ----------------------------------------------------------


def _space_payload(space: MemorySpace, memory_count: int = 0) -> dict[str, Any]:
    return {
        "id": space.id,
        "workspace_id": space.workspace_id,
        "name": space.name,
        "description": space.description,
        "is_default": space.is_default,
        "enabled": space.enabled,
        "memory_count": int(memory_count),
        "created_at": space.created_at,
        "updated_at": space.updated_at,
    }


def list_spaces_payload(services: MemoryServices) -> dict[str, Any]:
    """列出当前工作区的记忆空间；首次访问顺带建出默认空间。"""
    with services.database.connect() as conn:
        ensure_default_space(conn, services.workspace_id)
        spaces = list_memory_spaces(conn, services.workspace_id)
        counts = count_memories_by_space(conn, services.workspace_id)
    return {
        "spaces": [_space_payload(space, counts.get(space.id, 0)) for space in spaces],
        "default_space_id": default_space_id(services.workspace_id),
    }


def create_space(
    services: MemoryServices, *, name: str, description: str = ""
) -> dict[str, Any]:
    clean_name = (name or "").strip()
    if not clean_name:
        raise WebUIMemoryError("name must be a non-empty string")
    if len(clean_name) > 60:
        raise WebUIMemoryError("name must be at most 60 characters")
    now = _now_iso()
    space = MemorySpace(
        id=f"space-{uuid.uuid4().hex}",
        workspace_id=services.workspace_id,
        name=clean_name,
        description=(description or "").strip()[:200],
        created_at=now,
        updated_at=now,
    )
    with services.database.connect() as conn:
        ensure_default_space(conn, services.workspace_id)
        existing = list_memory_spaces(conn, services.workspace_id)
        if any(item.name.casefold() == clean_name.casefold() for item in existing):
            raise WebUIMemoryError("space name already exists", status=409)
        add_memory_space(conn, space)
    return {"space": _space_payload(space, 0)}


def update_space(
    services: MemoryServices,
    *,
    space_id: str,
    name: str | None = None,
    description: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    with services.database.connect() as conn:
        space = get_memory_space(conn, space_id)
        if space is None or space.workspace_id != services.workspace_id:
            raise WebUIMemoryError("space not found", status=404)
        if space.is_default and enabled is False:
            raise WebUIMemoryError("default space cannot be disabled")
        if name is not None:
            clean_name = (name or "").strip()
            if not clean_name:
                raise WebUIMemoryError("name must be a non-empty string")
            if len(clean_name) > 60:
                raise WebUIMemoryError("name must be at most 60 characters")
            others = [
                item for item in list_memory_spaces(conn, services.workspace_id)
                if item.id != space.id
            ]
            if any(item.name.casefold() == clean_name.casefold() for item in others):
                raise WebUIMemoryError("space name already exists", status=409)
            space.name = clean_name
        if description is not None:
            space.description = (description or "").strip()[:200]
        if enabled is not None:
            space.enabled = bool(enabled)
        space.updated_at = _now_iso()
        update_memory_space(conn, space)
        counts = count_memories_by_space(conn, services.workspace_id)
    return {"space": _space_payload(space, counts.get(space.id, 0))}


def _resolve_space(services: MemoryServices, *, space: str | None) -> MemorySpace | None:
    """解析显式选择的空间；未指定（或 ``default``）时返回 ``None``。"""
    if not space or space in ("", "default"):
        return None
    with services.database.connect() as conn:
        target = get_memory_space(conn, space)
    if target is None or not target.enabled:
        raise WebUIMemoryError("space not found", status=404)
    return target


def transfer_overflow_payload(
    services: MemoryServices, *, space_id: str | None = None
) -> dict[str, object]:
    """把投影放不下的热记忆转入记忆空间，返回逐条回执。"""
    from threadkeep.memory.space_transfer import transfer_hot_overflow

    try:
        report = transfer_hot_overflow(services, target_space_id=space_id or None)
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    return {
        "status": report.status,
        "workspace_id": report.workspace_id,
        "space_id": report.space_id,
        "space_name": report.space_name,
        "budget_chars": report.budget_chars,
        "receipts": [
            {
                "memory_id": receipt.memory_id,
                "space_id": receipt.space_id,
                "space_name": receipt.space_name,
                "index_state": receipt.index_state,
            }
            for receipt in report.receipts
        ],
    }


def _resolve_space_id(
    services: MemoryServices, *, space: str | None, workspace_id: str
) -> str:
    """把请求里的空间选择解析成落库的 ``space_id``。

    空值 → 该工作区默认空间；显式 id 必须存在、启用且同工作区，否则 404。
    """
    target = _resolve_space(services, space=space)
    if target is not None:
        if target.workspace_id != workspace_id:
            raise WebUIMemoryError("space not found", status=404)
        return target.id
    with services.database.connect() as conn:
        return ensure_default_space(conn, workspace_id).id


# ---------------------------------------------------------------------------
# 项目档案（spec 增量 2）
# ---------------------------------------------------------------------------


def _document_repo():
    from threadkeep.memory import documents as repo

    return repo


def _document_or_404(services: MemoryServices, document_id: str):
    repo = _document_repo()
    with services.database.connect() as conn:
        document = repo.get_document(conn, document_id)
    if document is None or document.workspace_id != services.workspace_id:
        raise WebUIMemoryError("document not found", status=404)
    return document


def list_documents_payload(
    services: MemoryServices,
    *,
    status: str | None = None,
    query: str | None = None,
    include_archived: bool = True,
    limit: int = 50,
) -> dict[str, Any]:
    repo = _document_repo()
    with services.database.connect() as conn:
        if query:
            documents = repo.search_documents(
                conn,
                query=query,
                workspace_id=services.workspace_id,
                include_archived=include_archived,
                limit=limit,
            )
        else:
            documents = repo.list_documents(
                conn,
                workspace_id=services.workspace_id,
                status=status,
                limit=limit,
            )
    return {"documents": [repo.document_payload(item) for item in documents]}


def fetch_document_payload(services: MemoryServices, document_id: str) -> dict[str, Any]:
    repo = _document_repo()
    document = _document_or_404(services, document_id)
    with services.database.connect() as conn:
        versions = repo.list_versions(conn, document_id, limit=20)
    return {
        "document": repo.document_payload(document),
        "versions": [repo.version_payload(item) for item in versions],
    }


def create_document_payload(
    services: MemoryServices,
    *,
    title: str,
    body: str = "",
    summary: str = "",
    tags: list[str] | None = None,
    space: str | None = None,
) -> dict[str, Any]:
    repo = _document_repo()
    space_id = ""
    if space:
        with services.database.connect() as conn:
            space_row = get_memory_space(conn, space)
        if space_row is None or space_row.workspace_id != services.workspace_id:
            raise WebUIMemoryError("space not found", status=404)
        space_id = space_row.id
    try:
        with services.database.connect() as conn:
            document = repo.create_document(
                conn,
                workspace_id=services.workspace_id,
                title=title,
                body=body,
                summary=summary,
                tags=tags,
                space_id=space_id,
                author="manual",
            )
    except ValueError as exc:
        raise WebUIMemoryError(str(exc)) from exc
    return {"document": repo.document_payload(document)}


def update_document_payload(
    services: MemoryServices,
    document_id: str,
    *,
    expected_version: int,
    title: str | None = None,
    body: str | None = None,
    summary: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    repo = _document_repo()
    try:
        with services.database.connect() as conn:
            document = repo.update_document(
                conn,
                document_id,
                expected_version=expected_version,
                title=title,
                body=body,
                summary=summary,
                tags=tags,
                author="manual",
            )
    except LookupError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=409) from exc
    return {"document": repo.document_payload(document)}


def archive_document_payload(
    services: MemoryServices, document_id: str, *, expected_version: int
) -> dict[str, Any]:
    repo = _document_repo()
    try:
        with services.database.connect() as conn:
            document = repo.archive_document(
                conn, document_id, expected_version=expected_version
            )
    except LookupError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=409) from exc
    return {"document": repo.document_payload(document)}


def restore_document_payload(
    services: MemoryServices, document_id: str, *, expected_version: int
) -> dict[str, Any]:
    repo = _document_repo()
    try:
        with services.database.connect() as conn:
            document = repo.restore_document(
                conn, document_id, expected_version=expected_version
            )
    except LookupError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=409) from exc
    return {"document": repo.document_payload(document)}


def export_document_payload(services: MemoryServices, document_id: str) -> dict[str, Any]:
    repo = _document_repo()
    document = _document_or_404(services, document_id)
    return {"markdown": repo.markdown_export(document)}


# ---------------------------------------------------------------------------
# 复盘建议（spec 增量 2）
# ---------------------------------------------------------------------------


def _review_repo():
    from threadkeep.memory import reviews as repo

    return repo


def list_suggestions_payload(
    services: MemoryServices,
    *,
    status: str | None = None,
    review_kind: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    repo = _review_repo()
    with services.database.connect() as conn:
        suggestions = repo.list_suggestions(
            conn,
            workspace_id=services.workspace_id,
            status=status,
            review_kind=review_kind,
            limit=limit,
        )
    return {"suggestions": [repo.suggestion_payload(item) for item in suggestions]}


def run_memory_review_payload(
    services: MemoryServices,
    *,
    session_id: str = "",
    turn_id: str = "",
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    repo = _review_repo()
    recorded = repo.run_memory_review(
        services,
        session_id=session_id,
        turn_id=turn_id,
        evidence=dict(evidence or {}),
    )
    return {"created": recorded, "count": len(recorded)}


def accept_suggestion_payload(
    services: MemoryServices,
    suggestion_id: str,
    *,
    expected_document_version: int | None = None,
    document_title: str | None = None,
) -> dict[str, Any]:
    repo = _review_repo()
    try:
        return repo.accept_suggestion(
            services,
            suggestion_id,
            expected_document_version=expected_document_version,
            document_title=document_title,
        )
    except LookupError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=409) from exc


def reject_suggestion_payload(
    services: MemoryServices, suggestion_id: str, *, reason: str = ""
) -> dict[str, Any]:
    repo = _review_repo()
    try:
        return repo.reject_suggestion(services, suggestion_id, reason=reason)
    except LookupError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=409) from exc

# ---------------------------------------------------------------------------
# 技能进化（增量 3）：版本快照、配对回测、采纳与回退
# ---------------------------------------------------------------------------

_SKILL_FILE = 'SKILL.md'


def _skill_evolution():
    from threadkeep.agent import skill_evolution

    return skill_evolution


def _skill_names(services: MemoryServices) -> list[str]:
    root = Path(services.database.workspace) / 'skills'
    if not root.is_dir():
        return []
    return sorted(
        child.name
        for child in root.iterdir()
        if child.is_dir() and (child / _SKILL_FILE).is_file()
    )


def list_skills_payload(services: MemoryServices) -> dict[str, Any]:
    """列出工作区技能及其最新版本号（没有版本记录时 version 为 0）。"""
    evolution = _skill_evolution()
    with services.database.connect() as conn:
        items = []
        for name in _skill_names(services):
            latest = evolution.current_version(
                conn, skill_name=name, workspace_id=services.workspace_id
            )
            items.append(
                {
                    'name': name,
                    'version': int(latest['version']) if latest else 0,
                    'sha256': latest['sha256'] if latest else '',
                    'content_chars': len(evolution.read_skill_content(
                        services.database.workspace, name
                    ) or ''),
                }
            )
    return {'skills': items}


def skill_versions_payload(services: MemoryServices, *, skill_name: str) -> dict[str, Any]:
    evolution = _skill_evolution()
    with services.database.connect() as conn:
        versions = evolution.list_versions(
            conn, skill_name=skill_name, workspace_id=services.workspace_id
        )
    return {'skill_name': skill_name, 'versions': versions}


def capture_skill_version_payload(services: MemoryServices, *, skill_name: str) -> dict[str, Any]:
    evolution = _skill_evolution()
    with services.database.connect() as conn:
        version = evolution.capture_version(
            conn,
            workspace=services.database.workspace,
            skill_name=skill_name,
            workspace_id=services.workspace_id,
            source='workspace',
            note='手动快照',
        )
        conn.commit()
    return {'version': version}


def suggest_skill_payload(
    services: MemoryServices,
    *,
    skill_name: str,
    content: str,
    title: str = '',
    rationale: str = '',
    confidence: float = 0.6,
) -> dict[str, Any]:
    evolution = _skill_evolution()
    with services.database.connect() as conn:
        payload = evolution.record_skill_suggestion(
            conn,
            skill_name=skill_name,
            content=content,
            title=title,
            rationale=rationale,
            confidence=confidence,
            workspace_id=services.workspace_id,
        )
        conn.commit()
    return {'suggestion': payload}


def _static_executor(content: str, case: Any) -> str:
    """内容断言执行器：技能正文本身即被测产物。"""
    return content


def run_skill_backtest_payload(
    services: MemoryServices,
    *,
    skill_name: str,
    cases: list[dict[str, Any]],
    candidate: str | None = None,
) -> dict[str, Any]:
    """配对回测；候选缺省取该技能最新待审阅建议的正文。"""
    evolution = _skill_evolution()
    parsed_cases = [
        evolution.EvalCase.from_payload(index, raw)
        for index, raw in enumerate(cases)
        if isinstance(raw, dict)
    ]
    parsed_cases = [case for case in parsed_cases if case.checks]
    if not parsed_cases:
        raise ValueError('回测需要至少一条带检查项的用例')
    with services.database.connect() as conn:
        baseline = evolution.read_skill_content(services.database.workspace, skill_name)
        if baseline is None:
            raise LookupError(f'技能不存在：{skill_name}')
        baseline_version = evolution.current_version(
            conn, skill_name=skill_name, workspace_id=services.workspace_id
        ) or {'version': 0}
        candidate_content = candidate
        if candidate_content is None:
            row = conn.execute(
                "SELECT content FROM review_suggestions "
                "WHERE workspace_id = ? AND review_kind = 'skill' AND target_kind = 'skill' "
                "AND status = 'pending' AND json_extract(evidence, '$.skill_name') = ? "
                "ORDER BY created_at DESC LIMIT 1",
                (services.workspace_id, skill_name),
            ).fetchone()
            if row is None:
                raise ValueError('没有可直接回测的候选正文，请提供 candidate')
            candidate_content = row['content']
        report = evolution.run_paired_backtest(
            conn,
            skill_name=skill_name,
            cases=parsed_cases,
            baseline_content=baseline,
            candidate_content=candidate_content,
            baseline_version=int(baseline_version['version']),
            executor=_static_executor,
            workspace_id=services.workspace_id,
        )
        conn.commit()
        history = evolution.list_backtests(
            conn, skill_name=skill_name, workspace_id=services.workspace_id
        )
    return {'backtest': report.to_payload(), 'history': history}


def adopt_skill_payload(
    services: MemoryServices, *, skill_name: str, content: str
) -> dict[str, Any]:
    evolution = _skill_evolution()
    try:
        with services.database.connect() as conn:
            version = evolution.adopt_skill(
                conn,
                workspace_root=services.database.workspace,
                skill_name=skill_name,
                content=content,
                note='人工采纳',
                workspace_id=services.workspace_id,
            )
            conn.commit()
    except LookupError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=409) from exc
    return {'version': version}


def rollback_skill_payload(
    services: MemoryServices, *, skill_name: str, version: int
) -> dict[str, Any]:
    evolution = _skill_evolution()
    with services.database.connect() as conn:
        returned = evolution.rollback_skill(
            conn,
            workspace_root=services.database.workspace,
            skill_name=skill_name,
            version=version,
            workspace_id=services.workspace_id,
        )
        conn.commit()
    return {'version': returned}


# ---------------------------------------------------------------------------
# 记忆空间合并（增量 4）：预览、执行、账本撤销
# ---------------------------------------------------------------------------


def _space_merge():
    from threadkeep.memory import space_merge

    return space_merge


def _space_or_404(services: MemoryServices, space_id: str) -> Any:
    with services.database.connect() as conn:
        space = get_memory_space(conn, space_id)
    if space is None:
        raise WebUIMemoryError(f"空间不存在：{space_id}", status=404)
    if space.workspace_id != services.workspace_id:
        raise WebUIMemoryError("空间不属于当前工作区", status=404)
    return space


def merge_spaces_payload(
    services: MemoryServices,
    *,
    source: str | None = None,
    target: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """空间合并：``dry_run`` 只预览，否则落库并记账。"""
    merge = _space_merge()
    if not source:
        raise WebUIMemoryError("source 空间不能为空", status=400)
    if not target:
        raise WebUIMemoryError("target 空间不能为空", status=400)
    _space_or_404(services, source)
    _space_or_404(services, target)
    try:
        report = merge.merge_spaces(
            services,
            source_space_id=source,
            target_space_id=target,
            dry_run=dry_run,
        )
    except LookupError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=400) from exc
    return {"merge": report.to_payload()}


def list_merge_runs_payload(services: MemoryServices) -> dict[str, Any]:
    merge = _space_merge()
    with services.database.connect() as conn:
        runs = merge.list_merge_runs(conn, workspace_id=services.workspace_id)
    return {"runs": runs}


def revert_merge_payload(services: MemoryServices, run_id: str) -> dict[str, Any]:
    merge = _space_merge()
    try:
        result = merge.revert_merge(services, run_id)
    except LookupError as exc:
        raise WebUIMemoryError(str(exc), status=404) from exc
    except ValueError as exc:
        raise WebUIMemoryError(str(exc), status=409) from exc
    return {"run": result}
