"""Agent 工具：维护跨会话生效的用户画像与工作规则。"""

from __future__ import annotations

import json
from typing import Any, Callable, ClassVar, cast

from threadkeep.agent.tools.base import Tool, ToolResult, tool_parameters
from threadkeep.agent.tools.schema import ArraySchema, StringSchema, tool_parameters_schema
from threadkeep.memory.runtime import RuntimeMemoryError, apply_runtime_mutation


def _memory_receipt(
    *,
    action: str,
    target: str,
    workspace_id: str,
    status: str,
    summary: str,
    memory_id: str | None = None,
) -> dict[str, Any]:
    return {
        "layer": "runtime",
        "action": action,
        "status": status,
        "summary": summary[:120],
        "target": target,
        "memory_id": memory_id,
        "workspace_id": workspace_id,
    }


@tool_parameters(
    tool_parameters_schema(
        action=StringSchema(
            "add（需要 content）、replace（需要 old_text 与 content）或 remove（需要 old_text）",
            enum=["add", "replace", "remove"],
        ),
        target=StringSchema(
            "user 写用户画像；memory 写当前项目的工作规则",
            enum=["user", "memory"],
        ),
        content=StringSchema(
            "要写入的条目正文", min_length=1, max_length=2000, nullable=True
        ),
        old_text=StringSchema(
            "要替换或移除的已有条目原文或其唯一片段",
            min_length=1,
            max_length=2000,
            nullable=True,
        ),
        importance=StringSchema(
            "critical 用于明确的必须/绝不规则；normal 为默认；low 用于低优先条目",
            enum=["critical", "normal", "low"],
            nullable=True,
        ),
        branches=ArraySchema(
            StringSchema("Git 分支名", min_length=1, max_length=200),
            description="仅 target=memory：限定条目只在列出的分支可见；传 [] 清除范围",
            nullable=True,
        ),
        required=["action", "target"],
    )
)
class RuntimeMemoryTool(Tool):
    """``runtime_memory``：add / replace / remove 一条热记忆。"""

    name: ClassVar[str] = "runtime_memory"
    description: ClassVar[str] = (
        "维护后续会话自动加载的用户画像（target=user）与工作规则（target=memory）。"
        "action 为 add、replace 或 remove：add 需要 content；replace 需要 old_text 与 content；"
        "remove 需要 old_text。old_text 可以是条目原文或其唯一片段。"
        "importance 可选 critical/normal/low（默认 normal）；branches 仅用于 target=memory，"
        "限定条目只在列出的 Git 分支生效，传 [] 清除范围，省略则保留原范围。"
        "只记录用户明确提出的长期偏好或规则；临时进度、猜测、密钥与检索到的旧资料不要写入。"
    )

    def __init__(
        self,
        database_provider: Callable[[], Any] | None,
        scope_provider: Callable[[], tuple[str, str | None]],
    ) -> None:
        self._get_database = database_provider
        self._get_scope = scope_provider

    @classmethod
    def create(cls, ctx: object) -> "RuntimeMemoryTool":
        attrs = getattr(ctx, "attributes", {}) or {}
        return cls(
            attrs.get("runtime_memory_database"),
            attrs.get("runtime_memory_scope") or (lambda: ("default", None)),
        )

    @classmethod
    def enabled(cls, ctx: object) -> bool:
        """记忆总开关关着时工具不出现（与 memory_space_recall / 记忆管理工具同模式）。"""
        attrs = getattr(ctx, "attributes", {}) or {}
        gate = attrs.get("runtime_memory_write_enabled")
        if callable(gate):
            try:
                return bool(gate())
            except Exception:  # noqa: BLE001 - 门控异常按关闭处理
                return False
        return attrs.get("runtime_memory_database") is not None

    async def execute(
        self,
        *,
        action: str,
        target: str,
        content: str | None = None,
        old_text: str | None = None,
        importance: str | None = None,
        branches: list[str] | None = None,
        **kwargs: Any,
    ) -> ToolResult:
        database = self._get_database() if self._get_database is not None else None
        if database is None:
            return ToolResult.error("运行时记忆不可用：记忆服务尚未初始化")
        workspace_id, branch = self._get_scope()
        request: dict[str, Any] = {"action": action}
        if content is not None:
            request["content"] = content
        if old_text is not None:
            request["old_text"] = old_text
        if importance is not None:
            request["importance"] = importance
        try:
            with database.connect() as conn:
                receipt = apply_runtime_mutation(
                    conn,
                    request,
                    target=target,
                    workspace_id=workspace_id,
                    branch=branch if target == "memory" else None,
                    branches=branches,
                )
        except RuntimeMemoryError as exc:
            return ToolResult.error(
                f"运行时记忆未写入：{exc}",
                receipt=_memory_receipt(
                    action=action,
                    target=target,
                    workspace_id=workspace_id,
                    status="failed",
                    summary=str(exc),
                ),
            )
        replaced = cast(dict[str, Any], receipt.get("replaced") or {})
        summary = (
            receipt.get("added")
            or replaced.get("to")
            or receipt.get("removed")
            or ""
        )
        entry = cast(dict[str, Any], receipt.get("entry") or {})
        status = "unchanged" if receipt.get("unchanged") else "written"
        return ToolResult(
            json.dumps(receipt, ensure_ascii=False),
            receipt=_memory_receipt(
                action=action,
                target=target,
                workspace_id=workspace_id,
                status=status,
                summary=str(summary),
                memory_id=entry.get("id"),
            ),
        )


__all__ = ["RuntimeMemoryTool"]
