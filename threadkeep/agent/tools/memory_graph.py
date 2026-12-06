"""Agent tools for linking and inspecting semantic-memory relations."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any, cast

from threadkeep.agent.tools.base import Tool, ToolResult, tool_parameters
from threadkeep.agent.tools.context import ToolContext, current_request_session_key
from threadkeep.agent.tools.schema import (
    IntegerSchema,
    NumberSchema,
    StringSchema,
    tool_parameters_schema,
)
from threadkeep.memory.semantic_graph import link_memory, list_related


def _provider(ctx: ToolContext, key: str) -> Callable[[], Any | None]:
    value = getattr(ctx, "attributes", {}).get(key)
    return value if callable(value) else lambda: value


def _visibility_provider(ctx: ToolContext) -> Callable[[], Sequence[str]]:
    resolve = ctx.attributes.get("memory_workspace_ids")

    def current() -> Sequence[str]:
        session_key = current_request_session_key()
        if session_key and callable(resolve):
            return cast(Sequence[str], resolve(session_key))
        return ("default",)

    return current


@tool_parameters(
    tool_parameters_schema(
        source_id=StringSchema("有向关系的源记忆 ID", min_length=1),
        target_id=StringSchema("有向关系的目标记忆 ID", min_length=1),
        relation=StringSchema("关系类型，默认 related", max_length=80),
        weight=NumberSchema(description="关系权重 0 到 1，默认 1", minimum=0, maximum=1),
        required=["source_id", "target_id"],
    )
)
class MemoryLinkTool(Tool):
    @property
    def name(self) -> str:
        return "memory_space_link"

    @property
    def description(self) -> str:
        return "在本工作区记忆与可见记忆之间建立或更新一条有向关系。"

    def __init__(self, database: Callable[[], Any | None], workspace: Callable[[], str]) -> None:
        self._database, self._workspace = database, workspace

    @classmethod
    def create(cls, ctx: ToolContext) -> Tool:
        visible = _visibility_provider(ctx)
        return cls(_provider(ctx, "runtime_memory_database"), lambda: visible()[-1])

    @classmethod
    def enabled(cls, ctx: ToolContext) -> bool:
        attrs = ctx.attributes
        gate = attrs.get("memory_write_enabled")
        return attrs.get("runtime_memory_database") is not None and bool(gate() if callable(gate) else gate)

    async def execute(
        self, *, source_id: str, target_id: str, relation: str = "related",
        weight: float = 1.0, **kwargs: Any,
    ) -> str:
        database = self._database()
        if database is None:
            return ToolResult.error("语义记忆存储不可用")
        try:
            result = link_memory(
                database, source_id=source_id, target_id=target_id,
                workspace_id=self._workspace(), relation=relation, weight=weight,
            )
        except (KeyError, IndexError, ValueError) as exc:
            return ToolResult.error(str(exc))
        return json.dumps(result, ensure_ascii=False)


@tool_parameters(
    tool_parameters_schema(
        id=StringSchema("要查询关联的记忆 ID", min_length=1),
        limit=IntegerSchema(description="最多返回关联记忆数", minimum=1, maximum=50),
        required=["id"],
    )
)
class MemoryRelatedTool(Tool):
    @property
    def name(self) -> str:
        return "memory_space_related"

    @property
    def description(self) -> str:
        return "查询当前工作区可见的关联记忆及其有向关系。"

    def __init__(self, database: Callable[[], Any | None], workspace_ids: Callable[[], Sequence[str]]) -> None:
        self._database, self._workspace_ids = database, workspace_ids

    @classmethod
    def create(cls, ctx: ToolContext) -> Tool:
        return cls(_provider(ctx, "runtime_memory_database"), _visibility_provider(ctx))

    @classmethod
    def enabled(cls, ctx: ToolContext) -> bool:
        return ctx.attributes.get("runtime_memory_database") is not None

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, *, id: str, limit: int = 50, **kwargs: Any) -> str:
        database = self._database()
        if database is None:
            return ToolResult.error("语义记忆存储不可用")
        try:
            items, edges, total = list_related(
                database, id, workspace_ids=self._workspace_ids(), limit=limit,
            )
        except KeyError as exc:
            return ToolResult.error(str(exc))
        return json.dumps({
            "items": [
                {"id": item.id, "content": item.content, "type": item.type.value,
                 "workspace_id": item.workspace_id}
                for item in items
            ],
            "edges": edges,
            "total": total,
        }, ensure_ascii=False)


@tool_parameters(
    tool_parameters_schema(
        id=StringSchema("要复核的记忆稳定 ID", min_length=1),
    )
)
class MemoryReviewTool(Tool):
    """复核一条记忆：确认它仍然有效，重置复核期。"""

    @property
    def name(self) -> str:
        return "memory_space_review"

    @property
    def description(self) -> str:
        return (
            "确认一条长期记忆仍然有效并重置它的复核期。"
            "记忆到期后只是待复核，不会失效；复核后下一个复核期重新开始。"
        )

    def __init__(self, database: Callable[[], Any | None]) -> None:
        self._database = database

    @classmethod
    def create(cls, ctx: ToolContext) -> Tool:
        return cls(_provider(ctx, "runtime_memory_database"))

    @classmethod
    def enabled(cls, ctx: ToolContext) -> bool:
        return ctx.attributes.get("runtime_memory_database") is not None

    async def execute(self, *, id: str, **kwargs: Any) -> str:
        database = self._database()
        if database is None:
            return ToolResult.error("语义记忆存储不可用")
        from threadkeep.memory.decay import mark_reviewed

        memory_id = (id or "").strip()
        if not memory_id:
            return ToolResult.error("id 不能为空")
        try:
            with database.connect() as conn:
                if not mark_reviewed(conn, memory_id):
                    return ToolResult.error("找不到该记忆")
        except Exception as exc:  # noqa: BLE001 - 复核失败不该打断对话
            return ToolResult.error(f"复核失败：{exc}")
        return json.dumps({"ok": True, "id": memory_id}, ensure_ascii=False)
