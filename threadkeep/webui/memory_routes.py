"""WebUI settings domain handler for memory management.

Mirrors ``settings_models.py`` / ``settings_system.py``: a transport-neutral
handler whose ``handle(action, request)`` dispatches against injected
operations and returns a ``SettingsRouteResult``. The router
(``settings_routes.py``) owns path → action mapping, WebSocket vs HTTP gating
and the transport layer.

Read actions are allowed over plain HTTP GET (subject to ``check_api_token``).
Write actions only via an authenticated WebSocket ``requestMutation`` —
enforced upstream by the ``_SETTINGS_MUTATION_PATHS`` allowlist in
``settings_routes.py``. This module neither knows about the WebSocket transport
nor about the concrete persistence implementation; it only calls the
``MemorySettingsOperations`` protocol.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Callable, overload

from threadkeep.webui.settings_contracts import (
    SettingsRequest,
    SettingsRouteResult,
    WebUISettingsError,
    query_first,
)


@dataclass(frozen=True)
class MemorySettingsOperations:
    """Transport-neutral entry points injected into the handler.

    Kept as a plain protocol so tests can substitute in-memory doubles and the
    gateway can wire the real ``memory_api`` actions. Every callable takes the
    workspace-scoped ``MemoryServices`` as its first argument.
    """

    list_memories: Callable[..., dict[str, Any]]
    search_memories: Callable[..., dict[str, Any]]
    fetch_memory: Callable[[str], dict[str, Any]]
    fetch_stats: Callable[[], dict[str, Any]]

    create_memory: Callable[..., dict[str, Any]]
    update_memory: Callable[..., dict[str, Any]]
    delete_memory: Callable[[str], dict[str, Any]]
    reindex_vector: Callable[[], dict[str, Any]]
    sync_vector: Callable[[], dict[str, Any]]
    refresh_memory_md: Callable[..., dict[str, Any]]  # 🆕 WU-4
    get_memory_md_content: Callable[..., dict[str, Any]]  # 🆕 WU-6: 读取 MEMORY.md 内容
    #: 按来源会话反查（工作台用）。默认 None，保持既有测试替身与旧接线可用。
    list_memories_by_session: Callable[..., dict[str, Any]] | None = None
    #: 运行时记忆（热记忆）：读一条 list、写两条 mutation。默认 None 保持旧替身可用。
    runtime_memory_list: Callable[..., dict[str, Any]] | None = None
    runtime_memory_upsert: Callable[..., dict[str, Any]] | None = None
    runtime_memory_delete: Callable[..., dict[str, Any]] | None = None
    #: 工作台用：按会话作用域投影运行时记忆（只读）。默认 None 保持旧替身可用。
    runtime_memory_for_session: Callable[..., dict[str, Any]] | None = None
    project_documents_workspaces: Callable[[], dict[str, Any]] | None = None
    project_documents_list: Callable[..., dict[str, Any]] | None = None
    project_document_detail: Callable[..., dict[str, Any]] | None = None
    project_document_create: Callable[..., dict[str, Any]] | None = None
    project_document_update: Callable[..., dict[str, Any]] | None = None
    project_document_archive: Callable[..., dict[str, Any]] | None = None
    project_document_delete: Callable[..., dict[str, Any]] | None = None
    semantic_recall: Callable[..., dict[str, Any]] | None = None
    semantic_graph: Callable[..., dict[str, Any]] | None = None
    semantic_related: Callable[..., dict[str, Any]] | None = None
    semantic_entities: Callable[..., dict[str, Any]] | None = None
    #: 复核一条记忆（重置复核期）。默认 None 保持旧替身可用。
    review_memory: Callable[[str], dict[str, Any]] | None = None
    #: 把一条已归档的记忆恢复为有效状态。默认 None 保持旧替身可用。
    restore_memory: Callable[[str], dict[str, Any]] | None = None
    #: 逐条记忆变更流水（审查页「有迹可循」）。默认 None 保持旧替身可用。
    list_memory_changes: Callable[..., dict[str, Any]] | None = None


PROJECT_DOCUMENT_WRITE_ACTIONS = frozenset({
    "project-document-create", "project-document-update", "project-document-archive", "project-document-delete",
})
PROJECT_DOCUMENT_ACTIONS = PROJECT_DOCUMENT_WRITE_ACTIONS | {
    "project-documents-workspaces", "project-documents-list", "project-document-detail",
}

# Canonical set of actions this domain understands; the settings router uses
# it to route ``("system", action)`` into this handler.
MEMORY_ACTION_NAMES = frozenset({
    "memory-list", "memory-list-by-session", "memory-search", "memory-get", "memory-stats",
    "memory-create", "memory-update", "memory-delete", "memory-review", "memory-restore",
    "memory-changes",
    "vector-reindex", "vector-sync",
    "memory-refresh-md",  # 🆕 WU-4
    "memory-get-md-content",  # 🆕 WU-6: 读取 MEMORY.md 内容
    "runtime-memory-list",
    "runtime-memory-upsert",
    "runtime-memory-delete",
    *PROJECT_DOCUMENT_ACTIONS,
    "semantic-recall", "semantic-graph", "semantic-related", "semantic-entities",
})


class MemorySettingsHandler:
    """Route a single memory-domain action against injected operations."""

    def __init__(self, operations: MemorySettingsOperations) -> None:
        self._ops = operations

    def handle(
        self,
        action: str,
        request: SettingsRequest,
    ) -> SettingsRouteResult:
        if action not in MEMORY_ACTION_NAMES:
            return SettingsRouteResult.failure(404, f"unknown memory action: {action}")
        try:
            payload = dispatch(self._ops, action, request)
        except WebUISettingsError as exc:
            code = exc.code
            if code is None and action in PROJECT_DOCUMENT_ACTIONS:
                code = "INVALID_INPUT" if exc.status == 400 else "STORAGE_UNAVAILABLE"
            return SettingsRouteResult.failure(
                exc.status,
                exc.message,
                code=code,
                details=exc.details,
            )
        except sqlite3.OperationalError as exc:
            # 记忆库是单写者（SQLite）。idle 提取/批量写入提交时，WebUI 删除会
            # 在 5s 默认 busy timeout 后抛 "database is locked"；上层统一兜成
            # 500 "WebUI mutation failed"，用户只看到「报错了」。这里明确成
            # 可重试的 503，并保留原始原因便于排障。
            text = str(exc).lower()
            if "locked" in text or "busy" in text:
                return SettingsRouteResult.failure(
                    503, "memory store is busy; retry in a moment"
                )
            return SettingsRouteResult.failure(503, f"memory store unavailable: {exc}")
        except sqlite3.Error as exc:
            return SettingsRouteResult.failure(500, f"memory store error: {exc}")
        return SettingsRouteResult.success(payload)


# ---- per-action dispatch ---------------------------------------------------


def dispatch(
    operations: MemorySettingsOperations,
    action: str,
    request: SettingsRequest,
) -> dict[str, Any]:
    query = request.query
    payload = request.payload or {}

    if action == "memory-list":
        return operations.list_memories(
            type=query_first(query, "type"),
            order=query_first(query, "order") or "created",
            limit=_maybe_int(query_first(query, "limit")),
            priority=query_first(query, "priority"),
            origin=query_first(query, "origin"),
            workspace=query_first(query, "workspace"),
            q=query_first(query, "q"),
        )

    if action == "semantic-recall":
        if operations.semantic_recall is None:
            raise WebUISettingsError("semantic memory service is not configured", status=503)
        query_text = (query_first(query, "q") or "").strip()
        if not query_text:
            raise WebUISettingsError("q must be a non-empty string")
        if len(query_text) > 200:
            raise WebUISettingsError("q must be at most 200 characters")
        return operations.semantic_recall(
            query=query_text,
            mode=query_first(query, "mode") or "smart",
            type=query_first(query, "type"),
            workspace=query_first(query, "workspace"),
            limit=_maybe_int(query_first(query, "limit"), default=10),
        )

    if action == "semantic-graph":
        if operations.semantic_graph is None:
            raise WebUISettingsError("semantic memory service is not configured", status=503)
        return operations.semantic_graph(
            workspace=query_first(query, "workspace"),
            limit=_maybe_int(query_first(query, "limit"), default=100),
        )

    if action == "semantic-related":
        if operations.semantic_related is None:
            raise WebUISettingsError("semantic memory service is not configured", status=503)
        memory_id = _id(query, payload)
        return operations.semantic_related(
            id=memory_id,
            workspace=query_first(query, "workspace"),
            limit=_maybe_int(query_first(query, "limit"), default=50),
        )

    if action == "semantic-entities":
        if operations.semantic_entities is None:
            raise WebUISettingsError("semantic memory service is not configured", status=503)
        return operations.semantic_entities(
            entity=query_first(query, "entity"),
            workspace=query_first(query, "workspace"),
        )

    if action == "memory-list-by-session":
        session_id = (query_first(query, "session_id") or "").strip()
        if not session_id:
            raise WebUISettingsError("session_id is required")
        return operations.list_memories_by_session(
            session_id=session_id,
            limit=_maybe_int(query_first(query, "limit")) or 20,
        )

    if action == "memory-search":
        text = (query_first(query, "q") or "").strip()
        if not text:
            raise WebUISettingsError("q must be a non-empty string")
        return operations.search_memories(
            text,
            type=query_first(query, "type"),
            limit=_maybe_int(query_first(query, "limit")),
            priority=query_first(query, "priority"),
            origin=query_first(query, "origin"),
            workspace=query_first(query, "workspace"),
            order=query_first(query, "order") or "created",
        )

    if action == "runtime-memory-list":
        handler = operations.runtime_memory_list
        if handler is None:
            raise WebUISettingsError("runtime memory is not configured")
        return handler(
            target=query_first(query, "target") or "memory",
            workspace_id=query_first(query, "workspace") or None,
        )

    if action == "runtime-memory-upsert":
        handler = operations.runtime_memory_upsert
        if handler is None:
            raise WebUISettingsError("runtime memory is not configured")
        act = str(payload.get("act") or "add").strip() or "add"
        target = str(payload.get("target") or "memory").strip() or "memory"
        branches = payload.get("branches")
        return handler(
            action=act,
            target=target,
            content=payload.get("content"),
            old_text=payload.get("old_text"),
            importance=payload.get("importance"),
            branches=list(branches) if isinstance(branches, list) else None,
            workspace_id=str(payload.get("workspace_id") or "").strip() or None,
        )

    if action == "runtime-memory-delete":
        handler = operations.runtime_memory_delete
        if handler is None:
            raise WebUISettingsError("runtime memory is not configured")
        return handler(id=_id(query, payload))

    if action == "project-documents-workspaces":
        handler = operations.project_documents_workspaces
        if handler is None:
            raise WebUISettingsError("project documents service is not configured", status=503)
        return handler()

    if action == "project-documents-list":
        handler = operations.project_documents_list
        if handler is None:
            raise WebUISettingsError("project documents service is not configured", status=503)
        workspace_id = (query_first(query, "workspaceId") or query_first(query, "workspace_id") or "").strip()
        if not workspace_id:
            raise WebUISettingsError("workspaceId is required")
        return handler(
            workspace_id=workspace_id,
            status=query_first(query, "status") or "active",
            query=query_first(query, "query") or "",
            cursor=query_first(query, "cursor"),
        )

    if action == "project-document-detail":
        handler = operations.project_document_detail
        if handler is None:
            raise WebUISettingsError("project documents service is not configured", status=503)
        workspace_id = (query_first(query, "workspaceId") or query_first(query, "workspace_id") or "").strip()
        document_id = _id(query, payload)
        if not workspace_id:
            raise WebUISettingsError("workspaceId is required")
        return handler(workspace_id=workspace_id, id=document_id)

    if action in PROJECT_DOCUMENT_WRITE_ACTIONS:
        allowed = {
            "project-document-create": {"workspaceId", "workspace_id", "requestId", "request_id", "title", "description", "content", "sourcePaths"},
            "project-document-update": {"workspaceId", "workspace_id", "requestId", "request_id", "id", "expectedRevision", "expected_revision", "title", "description", "content", "sourcePaths"},
            "project-document-archive": {"workspaceId", "workspace_id", "requestId", "request_id", "id", "expectedRevision", "expected_revision"},
            "project-document-delete": {"workspaceId", "workspace_id", "requestId", "request_id", "id", "expectedRevision", "expected_revision"},
        }[action]
        unknown = set(payload) - allowed
        if unknown:
            raise WebUISettingsError(f"unknown project document field: {sorted(unknown)[0]}")
        if any(value is None for value in payload.values()):
            raise WebUISettingsError("project document fields cannot be null")
        handler = {
            "project-document-create": operations.project_document_create,
            "project-document-update": operations.project_document_update,
            "project-document-archive": operations.project_document_archive,
            "project-document-delete": operations.project_document_delete,
        }[action]
        if handler is None:
            raise WebUISettingsError("project documents service is not configured", status=503)
        workspace_raw = payload.get("workspaceId", payload.get("workspace_id", ""))
        request_raw = payload.get("requestId", payload.get("request_id", ""))
        if not isinstance(workspace_raw, str) or not isinstance(request_raw, str):
            raise WebUISettingsError("workspaceId and requestId must be strings")
        workspace_id = workspace_raw.strip()
        request_id = request_raw.strip()
        if not workspace_id or not request_id:
            raise WebUISettingsError("workspaceId and requestId are required")
        document_id = str(payload.get("id") or "").strip()
        if action == "project-document-create":
            title = payload.get("title")
            content = payload.get("content")
            if not isinstance(title, str) or not title.strip() or not isinstance(content, str):
                raise WebUISettingsError("title and content are required")
            description = payload.get("description", "")
            if not isinstance(description, str):
                raise WebUISettingsError("description must be a string")
            create_kwargs: dict[str, Any] = {
                "workspace_id": workspace_id,
                "request_id": request_id,
                "title": title,
                "description": description,
                "content": content,
            }
            if "sourcePaths" in payload:
                source_paths = payload["sourcePaths"]
                if not isinstance(source_paths, list) or not all(isinstance(path, str) for path in source_paths):
                    raise WebUISettingsError("sourcePaths must be an array of strings")
                create_kwargs["source_paths"] = source_paths
            return handler(**create_kwargs)
        expected_revision = payload.get("expectedRevision", payload.get("expected_revision"))
        if not document_id or not isinstance(expected_revision, int) or isinstance(expected_revision, bool):
            raise WebUISettingsError("id and expectedRevision are required")
        if action in {"project-document-archive", "project-document-delete"}:
            return handler(
                workspace_id=workspace_id,
                id=document_id,
                request_id=request_id,
                expected_revision=expected_revision,
            )
        patch = {
            key: payload[key]
            for key in ("title", "description", "content")
            if key in payload
        }
        if "sourcePaths" in payload:
            if not isinstance(payload["sourcePaths"], list) or not all(isinstance(path, str) for path in payload["sourcePaths"]):
                raise WebUISettingsError("sourcePaths must be an array of strings")
            patch["source_paths"] = payload["sourcePaths"]
        if not patch:
            raise WebUISettingsError("at least one document field is required")
        return handler(
            workspace_id=workspace_id,
            id=document_id,
            request_id=request_id,
            expected_revision=expected_revision,
            **patch,
        )

    if action == "memory-get":
        return operations.fetch_memory(_id(query, payload))

    if action == "memory-stats":
        return operations.fetch_stats()

    if action == "memory-changes":
        handler = operations.list_memory_changes
        if handler is None:
            raise WebUISettingsError("memory change log is not configured")
        return handler(
            action=query_first(query, "action") or None,
            limit=_maybe_int(query_first(query, "limit")) or 50,
        )

    if action == "vector-reindex":
        return operations.reindex_vector()

    if action == "vector-sync":
        return operations.sync_vector()

    if action == "memory-create":
        if "content" not in payload:
            raise WebUISettingsError("content is required")
        return operations.create_memory(
            content=payload["content"],
            type=payload.get("type", "fact"),
            priority=payload.get("priority", "long_term"),
            importance_score=payload.get("importance_score", 0.5),
            tags=payload.get("tags") or [],
            subject=payload.get("subject", ""),
            predicate=payload.get("predicate", ""),
            metadata=payload.get("metadata"),
            workspace=payload.get("workspace"),
        )

    if action == "memory-update":
        kwargs = {
            key: payload[key]
            for key in (
                "content", "type", "priority", "importance_score",
                "tags", "subject", "predicate", "metadata",
            )
            if key in payload
        }
        return operations.update_memory(_id(query, payload), workspace=payload.get("workspace"), **kwargs)

    if action == "memory-delete":
        return operations.delete_memory(_id(query, payload))

    if action == "memory-review":
        if operations.review_memory is None:
            raise WebUISettingsError("memory service is not configured", status=503)
        return operations.review_memory(_id(query, payload))

    if action == "memory-restore":
        if operations.restore_memory is None:
            raise WebUISettingsError("memory service is not configured", status=503)
        return operations.restore_memory(_id(query, payload))

    if action == "memory-refresh-md":
        return operations.refresh_memory_md()

    if action == "memory-get-md-content":  # 🆕 WU-6
        return operations.get_memory_md_content()

    # Unreachable for known actions; kept as a guard against future additions.
    raise WebUISettingsError(f"unsupported memory action: {action}")


def _id(query: dict[str, list[str]], payload: dict[str, Any]) -> str:
    raw = query_first(query, "id") or payload.get("id")
    if not isinstance(raw, str) or not raw.strip():
        raise WebUISettingsError("id is required")
    return raw.strip()


@overload
def _maybe_int(raw: str | None, *, default: int) -> int: ...


@overload
def _maybe_int(raw: str | None) -> int | None: ...


def _maybe_int(raw: str | None, *, default: int | None = None) -> int | None:
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise WebUISettingsError("limit must be an integer")
