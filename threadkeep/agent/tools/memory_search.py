"""LLM-callable tool for on-demand semantic-memory recall.

运行时记忆（``runtime_memory``）负责每轮常驻注入；本工具只服务记忆空间的
按需检索，返回稳定 ID、正文、类型、工作区和相关度，供引用、关联或遗忘。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from typing import Any, Callable

from loguru import logger

from threadkeep.agent.tools.base import Tool, tool_parameters
from threadkeep.agent.tools.context import ToolContext, current_request_session_key
from threadkeep.agent.tools.schema import IntegerSchema, StringSchema, tool_parameters_schema


@tool_parameters(
    tool_parameters_schema(
        query=StringSchema("要召回的记忆内容、主题或关键词", min_length=1, max_length=200),
        mode=StringSchema(
            "smart 为混合召回，keyword 为文本检索，basic 为字面片段检索",
            enum=("smart", "keyword", "basic"),
        ),
        limit=IntegerSchema(description="最多返回条数", minimum=1, maximum=50),
        type=StringSchema(
            "按记忆类型过滤",
            enum=("fact", "preference", "skill", "error", "rule", "experience"),
            nullable=True,
        ),
        required=["query"],
    )
)
class MemoryRecallTool(Tool):
    """Structured semantic recall with stable memory IDs."""

    @property
    def name(self) -> str:
        return "memory_space_recall"

    @property
    def description(self) -> str:
        return (
            "从记忆空间按需召回结构化证据。返回稳定 id、正文、类型、工作区和相关度，"
            "适合需要引用、关联或进一步遗忘的记忆查询。常驻的用户画像与工作规则"
            "由 runtime_memory 维护，不在本工具范围内。"
        )

    def __init__(
        self,
        database_provider: Callable[[], Any | None],
        workspace_ids_provider: Callable[[str], Sequence[str]] | None = None,
    ) -> None:
        self._get_database = database_provider
        self._workspace_ids_provider = workspace_ids_provider

    @classmethod
    def create(cls, ctx: ToolContext) -> Tool:
        attrs = getattr(ctx, "attributes", {})

        def database_provider() -> Any | None:
            services = attrs.get("memory_services")
            if callable(services):
                services = services()
            if services is not None:
                return getattr(services, "database", None)
            provider = attrs.get("runtime_memory_database")
            return provider() if callable(provider) else provider

        def workspace_ids_provider(session_key: str) -> tuple[str, ...]:
            resolve = attrs.get("memory_workspace_ids")
            if resolve is None:
                return ("default",)
            return tuple(resolve(session_key))

        return cls(database_provider, workspace_ids_provider)

    @classmethod
    def enabled(cls, ctx: ToolContext) -> bool:
        attrs = getattr(ctx, "attributes", {})
        return attrs.get("memory_services") is not None or attrs.get("runtime_memory_database") is not None

    async def execute(
        self,
        *,
        query: str,
        mode: str = "smart",
        limit: int = 10,
        type: str | None = None,
        **kwargs: Any,
    ) -> str:
        database = self._get_database()
        if database is None:
            return json.dumps({"items": [], "query": query, "mode": mode}, ensure_ascii=False)
        session_key = current_request_session_key()
        try:
            workspace_ids = (
                tuple(self._workspace_ids_provider(session_key))
                if self._workspace_ids_provider is not None and session_key
                else ("default",)
            )
            from threadkeep.memory.semantic_recall import recall_semantic

            rows = await asyncio.to_thread(
                recall_semantic, database, query, mode=mode, limit=limit,
                workspace_ids=workspace_ids, memory_type=type, record_access=True,
            )
            return json.dumps(
                {
                    "items": [
                        {
                            "id": memory.id,
                            "content": memory.content,
                            "type": memory.type.value,
                            "workspace_id": memory.workspace_id,
                            "relevance": relevance,
                        }
                        for memory, relevance in rows
                    ],
                    "query": query,
                    "mode": mode,
                },
                ensure_ascii=False,
            )
        except Exception as exc:  # noqa: BLE001 - recall must not interrupt a turn
            logger.warning("memory_space_recall failed: {}", exc)
            return json.dumps(
                {"items": [], "query": query, "mode": mode, "error": str(exc)},
                ensure_ascii=False,
            )

    @property
    def read_only(self) -> bool:
        return True
