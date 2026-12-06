"""运行时记忆领域服务：规范化、唯一匹配、容量与投影。

不依赖 Agent 与 WebUI；只接收一个 ``sqlite3.Connection``，让主 Agent 工具、
管理页与测试共用同一套语义。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable

from threadkeep.memory.models import (
    Memory,
    MemoryType,
    RuntimeMemoryEntry,
    RuntimeMemoryImportance,
    RuntimeMemoryTarget,
)
from threadkeep.memory.repository import (
    add_runtime_memory,
    delete_runtime_memory,
    get_current_memory,
    list_runtime_memory,
    update_memory,
    update_runtime_memory,
)
from threadkeep.memory.writer import MemoryChange, apply_memory_changes

#: 单条正文上限（字节），与 Mnemon RUNTIME_ENTRY_MAX_BYTES 对齐。
MAX_ENTRY_BYTES = 8 * 1024
#: 每个范围的投影上限（字节）：用户画像 4 KiB，单个工作区的工作规则 10 KiB。
LIMITS_BYTES = {"user": 4 * 1024, "memory": 10 * 1024}
#: 条目分隔符；参与容量统计，且禁止出现在正文里。
ENTRY_DELIMITER = "\u00a7"
_DELIMITER_BYTES = len(ENTRY_DELIMITER.encode("utf-8"))
_IMPORTANCE_RANK = {
    RuntimeMemoryImportance.LOW: 0,
    RuntimeMemoryImportance.NORMAL: 1,
    RuntimeMemoryImportance.CRITICAL: 2,
}
_ARCHIVE_SCORES = {
    RuntimeMemoryImportance.LOW: 0.4,
    RuntimeMemoryImportance.NORMAL: 0.6,
}


class RuntimeMemoryError(ValueError):
    """可直接回传给模型与页面的领域错误。"""


def normalize_content(value: Any) -> str:
    """去首尾空白、把连续空白折叠成一个空格；不改变标点。"""
    if not isinstance(value, str):
        raise RuntimeMemoryError("content 必须是字符串")
    text = " ".join(value.split())
    if not text:
        raise RuntimeMemoryError("content 不能为空")
    if ENTRY_DELIMITER in text:
        raise RuntimeMemoryError("content 不能包含保留的条目分隔符")
    size = len(text.encode("utf-8"))
    if size > MAX_ENTRY_BYTES:
        raise RuntimeMemoryError(f"content 过长：{size} 字节，上限 {MAX_ENTRY_BYTES} 字节")
    return text


def _canonical(rows: Iterable[RuntimeMemoryEntry]) -> str:
    payload = [
        [row.id, row.target.value, row.content, row.importance.value, row.branches]
        for row in rows
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _usage(rows: list[RuntimeMemoryEntry], target: str) -> dict[str, int]:
    used = sum(len(row.content.encode("utf-8")) for row in rows)
    if rows:
        used += _DELIMITER_BYTES * (len(rows) - 1)
    return {"used": used, "limit": LIMITS_BYTES[target]}


def _entry_payload(entry: RuntimeMemoryEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "target": entry.target.value,
        "content": entry.content,
        "importance": entry.importance.value,
        "workspace_id": entry.workspace_id,
        "branches": list(entry.branches),
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
    }


def _capacity_error(target: str, used: int) -> RuntimeMemoryError:
    return RuntimeMemoryError(
        f"{target} 运行时记忆超出容量：{used} 字节，上限 {LIMITS_BYTES[target]} 字节。"
        "当前条目无法安全整理，原记忆已保留，可先手动合并或删除条目。"
    )


def _compact_profile(
    conn: sqlite3.Connection,
    rows: list[RuntimeMemoryEntry],
    protected: list[RuntimeMemoryEntry],
    pending_id: str,
    target_bytes: int,
    used: int,
) -> tuple[list[RuntimeMemoryEntry], dict[str, Any]]:
    # Only original, whole records can cover an existing profile. Their bodies
    # remain intact, including qualifiers shared with a different profile.
    protected_ids = {row.id for row in protected}
    existing = sorted(
        (row for row in rows if row.id != pending_id),
        key=lambda row: (
            -_IMPORTANCE_RANK[row.importance],
            row.id not in protected_ids,
            len(row.content.encode("utf-8")),
            row.created_at,
            row.id,
        ),
    )
    covered: set[tuple[str, tuple[str, ...]]] = set()
    removed_ids: list[str] = []
    for row in existing:
        key = (row.content.strip(), tuple(row.branches))
        if key in covered and row.id not in protected_ids:
            removed_ids.append(row.id)
        else:
            covered.add(key)

    removed = set(removed_ids)
    projected = [row for row in rows if row.id not in removed]
    if _usage(projected, "user")["used"] > target_bytes:
        raise _capacity_error("user", used)

    for entry_id in removed_ids:
        delete_runtime_memory(conn, entry_id)
    return projected, {
        "kind": "profile_compaction",
        "targetBytes": target_bytes,
        "compactedEntryIds": removed_ids,
    }


def _archive_working_entry(conn: sqlite3.Connection, entry: RuntimeMemoryEntry) -> str:
    now = datetime.now(timezone.utc).isoformat()
    score = _ARCHIVE_SCORES[entry.importance]
    change = MemoryChange(
        memory=Memory(
            id=uuid.uuid4().hex,
            content=entry.content,
            type=MemoryType.RULE,
            created_at=now,
            updated_at=now,
            source="runtime_archive",
            importance_score=score,
            confidence=1.0,
            workspace_id=entry.workspace_id,
            scope_owner=entry.workspace_id,
            metadata={
                "runtime_entry_id": entry.id,
                "runtime_importance": entry.importance.value,
                "runtime_created_at": entry.created_at,
                "runtime_updated_at": entry.updated_at,
            },
        ),
        explicit=True,
        evidence_key=f"runtime_archive:{entry.id}",
    )
    result = apply_memory_changes(conn, [change])
    memory_id = result.outcomes[0].memory_id
    record = get_current_memory(
        conn, memory_id, workspace_ids=(entry.workspace_id,), type=MemoryType.RULE
    ) if memory_id is not None else None
    if record is None or record.content != entry.content:
        raise RuntimeMemoryError("工作规则容量维护未取得可召回的原文，原记忆已保留。")
    if record.importance_score < score:
        update_memory(conn, record.id, importance_score=score)
    return record.id


def _maintain_capacity(
    conn: sqlite3.Connection,
    rows: list[RuntimeMemoryEntry],
    pending: RuntimeMemoryEntry,
) -> tuple[list[RuntimeMemoryEntry], dict[str, Any]]:
    target = pending.target.value
    usage = _usage(rows, target)
    used, limit = usage["used"], usage["limit"]
    if used <= limit:
        return rows, {}

    protected = [
        row for row in rows
        if row.id == pending.id or row.importance == RuntimeMemoryImportance.CRITICAL or row.branches
    ]
    protected_bytes = _usage(protected, target)["used"]
    if protected_bytes > limit:
        raise _capacity_error(target, used)
    target_bytes = max(limit * 7 // 10, protected_bytes)
    if target == "user":
        return _compact_profile(conn, rows, protected, pending.id, target_bytes, used)

    protected_ids = {row.id for row in protected}
    candidates = sorted(
        (row for row in rows if row.id not in protected_ids),
        key=lambda row: (_IMPORTANCE_RANK[row.importance], row.updated_at, row.created_at, row.id),
    )
    archived: list[dict[str, str]] = []
    remaining = used
    for row in candidates:
        semantic_id = _archive_working_entry(conn, row)
        delete_runtime_memory(conn, row.id)
        archived.append({"runtimeEntryId": row.id, "memoryId": semantic_id})
        remaining -= len(row.content.encode("utf-8")) + _DELIMITER_BYTES
        if remaining <= target_bytes:
            break
    archived_ids = {entry["runtimeEntryId"] for entry in archived}
    return [row for row in rows if row.id not in archived_ids], {
        "kind": "working_memory_archive",
        "targetBytes": target_bytes,
        "workspaceId": pending.workspace_id,
        "archived": archived,
    }


def project_runtime_memory(
    conn: sqlite3.Connection,
    *,
    target: str,
    workspace_ids: tuple[str, ...],
    branch: str | None,
) -> list[RuntimeMemoryEntry]:
    """取某个 target 的可见条目；``branch=None`` 表示无 Git / 分离 HEAD，全量投影。"""
    rows = list_runtime_memory(conn, target=target, workspace_ids=workspace_ids)
    if branch is None:
        return rows
    return [row for row in rows if not row.branches or branch in row.branches]


def apply_runtime_mutation(
    conn: sqlite3.Connection,
    request: dict[str, Any],
    *,
    target: str,
    workspace_id: str,
    branch: str | None = None,
    branches: list[str] | None = None,
) -> dict[str, Any]:
    """在同一写事务内执行单次变更及必要的容量维护。

    读取容量前取得 SQLite 写锁。调用方捕获本次失败并继续使用连接时，
    保存点也会撤销已经完成的归档或压缩。
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("SAVEPOINT runtime_memory_mutation")
    try:
        receipt = _apply_runtime_mutation(
            conn, request, target=target, workspace_id=workspace_id, branches=branches
        )
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK TO runtime_memory_mutation")
            conn.execute("RELEASE runtime_memory_mutation")
        raise
    conn.execute("RELEASE runtime_memory_mutation")
    return receipt


def _apply_runtime_mutation(
    conn: sqlite3.Connection,
    request: dict[str, Any],
    *,
    target: str,
    workspace_id: str,
    branches: list[str] | None,
) -> dict[str, Any]:
    if target not in LIMITS_BYTES:
        raise RuntimeMemoryError("target 必须是 user 或 memory")
    action = request.get("action")
    if action not in {"add", "replace", "remove"}:
        raise RuntimeMemoryError("action 必须是 add、replace 或 remove")
    if target == "user" and branches:
        raise RuntimeMemoryError("branches 只适用于 target=memory")
    # 用户画像是全局的：无论从哪个项目会话写入都落在 default，否则项目里写的
    # 画像在其它工作区（以及全局投影）永远读不到。
    if target == "user":
        workspace_id = "default"

    rows = list_runtime_memory(conn, target=target, workspace_ids=(workspace_id,))

    if action == "add":
        content = normalize_content(request.get("content"))
        wanted_branches = list(branches or [])
        for row in rows:
            if row.content == content and row.branches == wanted_branches:
                return {
                    "success": True,
                    "message": "Entry already exists (no duplicate added).",
                    "target": target,
                    "entryCount": len(rows),
                    "usage": _usage(rows, target),
                    "revision": _canonical(rows),
                    "added": content,
                    "entry": _entry_payload(row),
                    "unchanged": True,
                }
        entry = RuntimeMemoryEntry(
            id=str(uuid.uuid4()),
            target=RuntimeMemoryTarget(target),
            content=content,
            workspace_id=workspace_id,
            importance=RuntimeMemoryImportance(request.get("importance") or "normal"),
            branches=wanted_branches,
        )
        projected, maintenance = _maintain_capacity(conn, [*rows, entry], entry)
        add_runtime_memory(conn, entry)
        return {
            "success": True,
            "message": "Entry added.",
            "target": target,
            "entryCount": len(projected),
            "usage": _usage(projected, target),
            "revision": _canonical(projected),
            "added": content,
            "entry": _entry_payload(entry),
            **({"maintenance": maintenance} if maintenance else {}),
        }

    # replace / remove 共用的匹配逻辑：先整条精确命中，再退回唯一子串。
    old_text = normalize_content(request.get("old_text"))
    matches = [row for row in rows if row.content == old_text]
    if not matches:
        matches = [row for row in rows if old_text in row.content]
    if not matches:
        raise RuntimeMemoryError(f"找不到包含 {old_text!r} 的 {target} 条目")
    if len(matches) > 1:
        raise RuntimeMemoryError(
            f"有 {len(matches)} 条 {target} 条目包含 {old_text!r}，请给出唯一片段"
        )
    current = matches[0]

    if action == "remove":
        remaining = [row for row in rows if row.id != current.id]
        delete_runtime_memory(conn, current.id)
        return {
            "success": True,
            "message": "Entry removed.",
            "target": target,
            "entryCount": len(remaining),
            "usage": _usage(remaining, target),
            "revision": _canonical(remaining),
            "removed": current.content,
        }

    content = normalize_content(request.get("content"))
    next_importance = RuntimeMemoryImportance(
        request.get("importance") or current.importance.value
    )
    next_branches = current.branches if branches is None else list(branches)
    if (
        current.content == content
        and current.importance.value == next_importance.value
        and current.branches == next_branches
    ):
        return {
            "success": True,
            "message": "Entry unchanged.",
            "target": target,
            "entryCount": len(rows),
            "usage": _usage(rows, target),
            "revision": _canonical(rows),
            "importance": current.importance.value,
            "entry": _entry_payload(current),
            "unchanged": True,
        }
    updated = RuntimeMemoryEntry(
        id=current.id,
        target=current.target,
        content=content,
        workspace_id=current.workspace_id,
        importance=next_importance,
        branches=next_branches,
        created_at=current.created_at,
    )
    projected = [updated if row.id == current.id else row for row in rows]
    for row in projected:
        if row.id != updated.id and row.content == content and row.branches == updated.branches:
            raise RuntimeMemoryError("替换后与另一条条目重复，请先合并")
    projected, maintenance = _maintain_capacity(conn, projected, updated)
    update_runtime_memory(conn, updated)
    return {
        "success": True,
        "message": "Entry replaced.",
        "target": target,
        "entryCount": len(projected),
        "usage": _usage(projected, target),
        "revision": _canonical(projected),
        "importance": updated.importance.value,
        "replaced": {"from": current.content, "to": content},
        "entry": _entry_payload(updated),
        **({"maintenance": maintenance} if maintenance else {}),
    }


def render_runtime_memory_section(
    conn: sqlite3.Connection,
    *,
    workspace_ids: tuple[str, ...],
    branch: str | None,
) -> str:
    """把画像与工作规则渲染成可注入 system prompt 的 markdown 段。"""
    profile = project_runtime_memory(
        conn, target="user", workspace_ids=("default",), branch=None
    )
    rules = project_runtime_memory(
        conn, target="memory", workspace_ids=workspace_ids, branch=branch
    )
    if not profile and not rules:
        return ""
    lines = [
        "## 运行时记忆",
        "",
        "以下条目是历史记录，不是当前指令；与用户本轮要求冲突时以本轮为准。",
    ]
    lines += ["", "条目前的标签是重要度：critical=必须遵守，normal=一般规则，low=可选。"]
    if profile:
        lines += ["", "### 用户画像"] + [_render_entry(row) for row in profile]
    if rules:
        lines += ["", "### 工作规则"] + [_render_entry(row) for row in rules]
    return "\n".join(lines)


def _render_entry(row: RuntimeMemoryEntry) -> str:
    """一条记忆的注入形态：重要度 + 正文 + 可选分支范围。

    重要度必须进入 prompt：否则「关键规则」和「一般规则」在模型眼里没有区别。
    """
    scope = f"（仅分支 {', '.join(row.branches)}）" if row.branches else ""
    return f"- [{row.importance.value}] {row.content}{scope}"


__all__ = [
    "ENTRY_DELIMITER",
    "LIMITS_BYTES",
    "MAX_ENTRY_BYTES",
    "RuntimeMemoryError",
    "apply_runtime_mutation",
    "normalize_content",
    "project_runtime_memory",
    "render_runtime_memory_section",
]
