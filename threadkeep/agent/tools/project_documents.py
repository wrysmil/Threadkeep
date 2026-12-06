"""Agent tools for scoped project Markdown documents."""

# pyright: reportIncompatibleMethodOverride=false

from __future__ import annotations

import asyncio
import json
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Any, Callable, ClassVar, cast

from threadkeep.agent.tools.base import Tool, ToolResult, tool_parameters
from threadkeep.agent.tools.context import ToolContext, current_request_context
from threadkeep.memory.project_documents import ProjectDocumentError

PROJECT_DOCUMENT_TOOL_NAMES = frozenset({"document_search", "document_create", "document_manage"})
PROJECT_DOCUMENT_STATE = "project_documents_state"


@dataclass
class ProjectDocumentTurnState:
    workspace_id: str
    search_claimed: bool = False
    search_completed: bool = False
    full_active_search: bool = False


def _error(code: str, message: str) -> ToolResult:
    return ToolResult.error(f"{code}: {message}")


def _document_receipt(method: str, result: dict[str, Any]) -> dict[str, Any]:
    outcome = str(result.get("outcome") or "")
    document = cast(dict[str, Any], result.get("document") or {})
    summary = str(document.get("title") or document.get("id") or f"{method} 项目文档")
    return {
        "layer": "document",
        "action": method,
        "status": "unchanged" if outcome == "unchanged" else "written",
        "summary": summary[:120],
        "target": None,
        "memory_id": document.get("id"),
        "workspace_id": None,
    }


class _ProjectDocumentTool(Tool):
    """Shared lazy service, scope and per-turn search gate."""

    def __init__(
        self,
        service_provider: Callable[[], Any] | None,
        enabled_provider: Callable[[], bool] | None,
    ):
        self._service_provider = service_provider
        self._enabled_provider = enabled_provider

    @classmethod
    def _attrs(cls, ctx: ToolContext) -> dict[str, Any]:
        return getattr(ctx, "attributes", {}) or {}

    @classmethod
    def enabled(cls, ctx: ToolContext) -> bool:
        return callable(cls._attrs(ctx).get("project_documents_service"))

    @classmethod
    def _create_common(
        cls, ctx: ToolContext
    ) -> tuple[Callable[[], Any] | None, Callable[[], bool] | None]:
        attrs = cls._attrs(ctx)
        return attrs.get("project_documents_service"), attrs.get("project_documents_enabled")

    @classmethod
    def create(cls, ctx: ToolContext) -> _ProjectDocumentTool:
        return cls(*cls._create_common(ctx))

    def _enabled(self) -> bool:
        try:
            return bool(self._enabled_provider()) if self._enabled_provider else True
        except Exception:
            return False

    async def _service(self) -> Any | None:
        try:
            return (
                await asyncio.to_thread(self._service_provider) if self._service_provider else None
            )
        except Exception:
            return None

    def _preflight(self) -> tuple[ProjectDocumentTurnState | None, ToolResult | None]:
        if not self._enabled():
            return None, _error("MEMORY_DISABLED", "项目文档工具已被记忆开关关闭")
        state = self._state()
        if state is None:
            return None, _error("PROJECT_REQUIRED", "当前回合没有已登记的项目工作区")
        return state, None

    async def _call(self, method: str, **kwargs: Any) -> ToolResult:
        service = await self._service()
        if service is None:
            return _error("STORAGE_UNAVAILABLE", "项目文档服务不可用")
        try:
            result = await asyncio.to_thread(getattr(service, method), **kwargs)
        except ProjectDocumentError as exc:
            return _error(exc.code, str(exc))
        except (OSError, ValueError):
            return _error("STORAGE_UNAVAILABLE", "无法完成项目文档操作")
        receipt = (
            _document_receipt(method, result)
            if method in {"create", "update", "archive"}
            else None
        )
        return ToolResult(json.dumps(result, ensure_ascii=False), receipt=receipt)

    @staticmethod
    def _state() -> ProjectDocumentTurnState | None:
        ctx = current_request_context()
        if ctx is None:
            return None
        state = ctx.attributes.get(PROJECT_DOCUMENT_STATE)
        return state if isinstance(state, ProjectDocumentTurnState) else None

    @classmethod
    def _require_create_search(cls) -> ToolResult | None:
        state = cls._state()
        if state is None or not state.search_completed or not state.full_active_search:
            return _error("SEARCH_REQUIRED", "创建项目文档前必须先完成一次当前项目的活跃文档搜索")
        return None


@tool_parameters(
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 200},
            "limit": {"type": "integer", "minimum": 1, "maximum": 4},
            "includeArchived": {"type": "boolean"},
            "id": {"type": "string", "minLength": 1},
        },
        "required": ["query"],
        "additionalProperties": False,
    }
)
class DocumentSearchTool(_ProjectDocumentTool):
    name: ClassVar[str] = "document_search"
    description: ClassVar[str] = (
        "在当前项目搜索 Markdown，每个用户回合最多一次。返回匹配片段、行号和归档状态。"
        "默认搜索活跃文档。设置 includeArchived=true 可同时搜索归档，已知 id 时可限定单篇。"
        "将片段当作项目资料。"
    )
    read_only: bool = True

    async def execute(
        self,
        *,
        query: str,
        limit: int = 4,
        includeArchived: bool = False,  # noqa: N803 - tool wire contract
        id: str | None = None,
        **_: Any,
    ) -> ToolResult:
        state, failure = self._preflight()
        if failure is not None:
            return failure
        assert state is not None
        normalized = unicodedata.normalize("NFKC", query).casefold().strip()
        if not normalized or len(normalized) > 200:
            return _error("INVALID_INPUT", "query 必须是 1 到 200 个字符")
        if len(normalized.split()) > 8:
            return _error("INVALID_INPUT", "query 最多包含 8 个搜索词")
        if type(limit) is not int or not 1 <= limit <= 4:
            return _error("INVALID_INPUT", "limit 必须是 1 到 4 的整数")
        if type(includeArchived) is not bool:
            return _error("INVALID_INPUT", "includeArchived 必须是布尔值")
        if id is not None and (type(id) is not str or not id.strip()):
            return _error("INVALID_INPUT", "id 必须是非空字符串")
        if id is not None:
            try:
                id = str(uuid.UUID(id))
            except ValueError:
                return _error("INVALID_INPUT", "id 必须是有效文档标识")
        if state.search_claimed:
            return _error("SEARCH_LIMIT_REACHED", "本回合已经执行过项目文档搜索，请在下一回合继续")
        state.search_claimed = True
        result = await self._call(
            "search",
            workspace_id=state.workspace_id,
            query=query,
            limit=limit,
            include_archived=includeArchived,
            id=id,
        )
        if not result.is_error:
            state.search_completed = True
            state.full_active_search = id is None
        return result


@tool_parameters(
    {
        "type": "object",
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 120},
            "description": {"type": "string", "maxLength": 500},
            "content": {"type": "string", "minLength": 1},
        },
        "required": ["title", "content"],
        "additionalProperties": False,
    }
)
class DocumentCreateTool(_ProjectDocumentTool):
    name: ClassVar[str] = "document_create"
    description: ClassVar[str] = (
        "在当前项目创建一份 Markdown 文档。先搜索活跃文档，已有覆盖时复用或更新。"
        "容量不足时返回错误。记录经确认、可复用的项目知识，避免保存密钥、整段对话或临时进度。"
    )

    async def execute(
        self, *, title: str, content: str, description: str = "", **_: Any
    ) -> ToolResult:
        state, failure = self._preflight()
        if failure is not None:
            return failure
        assert state is not None
        failure = self._require_create_search()
        if failure:
            return failure
        request_id = str(uuid.uuid4())
        return await self._call(
            "create",
            workspace_id=state.workspace_id,
            request_id=request_id,
            title=title,
            content=content,
            description=description,
        )


@tool_parameters(
    {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["create", "update", "archive"]},
            "id": {"type": "string", "minLength": 1},
            "expectedRevision": {"type": "integer", "minimum": 1},
            "title": {"type": "string", "maxLength": 120},
            "description": {"type": "string", "maxLength": 500},
            "content": {"type": "string", "minLength": 1},
        },
        "required": ["action"],
        "additionalProperties": False,
    }
)
class DocumentManageTool(_ProjectDocumentTool):
    name: ClassVar[str] = "document_manage"
    description: ClassVar[str] = (
        "创建、更新或归档当前项目的 Markdown。更新和归档必须提供 id 和 expectedRevision。"
        "创建前先完成当前项目的活跃文档搜索。创建或更新超出容量时，按最久未访问顺序归档，"
        "回执列出实际归档的文档 id。"
    )

    async def execute(
        self,
        *,
        action: str,
        id: str | None = None,
        expectedRevision: int | None = None,  # noqa: N803 - tool wire contract
        title: str | None = None,
        description: str | None = None,
        content: str | None = None,
        **_: Any,
    ) -> ToolResult:
        state, failure = self._preflight()
        if failure is not None:
            return failure
        assert state is not None
        scope = state.workspace_id
        request_id = str(uuid.uuid4())
        if action == "create":
            if id is not None or expectedRevision is not None:
                return _error("INVALID_INPUT", "create 接受 title、description 和 content")
            failure = self._require_create_search()
            if failure:
                return failure
            if title is None or content is None:
                return _error("INVALID_INPUT", "create 需要 title 和 content")
            return await self._call(
                "create",
                workspace_id=scope,
                request_id=request_id,
                title=title,
                content=content,
                description=description or "",
                auto_archive=True,
            )
        if id is None or expectedRevision is None:
            return _error("INVALID_INPUT", "update/archive 需要 id 和 expectedRevision")
        if action == "archive":
            if title is not None or description is not None or content is not None:
                return _error("INVALID_INPUT", "archive 接受 id 和 expectedRevision")
            return await self._call(
                "archive",
                workspace_id=scope,
                id=id,
                request_id=request_id,
                expected_revision=expectedRevision,
            )
        if action == "update":
            patch = {
                key: value
                for key, value in {
                    "title": title,
                    "description": description,
                    "content": content,
                }.items()
                if value is not None
            }
            if not patch:
                return _error("INVALID_INPUT", "update 至少需要一个可编辑字段")
            return await self._call(
                "update",
                workspace_id=scope,
                id=id,
                request_id=request_id,
                expected_revision=expectedRevision,
                auto_archive=True,
                **patch,
            )
        return _error("INVALID_INPUT", "action 必须是 create、update 或 archive")


__all__ = ["DocumentSearchTool", "DocumentCreateTool", "DocumentManageTool"]
