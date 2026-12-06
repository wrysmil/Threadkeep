"""每日盘账（``memory_consolidate``）：规则级去重 + 复核排期 + 留存衰减 + 归档。

与 Dream 的分工：Dream（每 2h）做增量抽取；本模块（每天 1 次）扫全库，只做
规则级运算——零 LLM 调用，带时限与 checkpoint，超时下次续跑。Dream 的
``interval_h`` 降频会放大单次增量导致上下文截断，所以两件事永远分开跑。

engram 式生命周期（Gentleman 复核排期 + Raya 留存曲线）::

    review_due = now >= review_after（按类型周期，到期只是「待复核」）
    retention  = huber(age_days / half_life_days)
    effective  = importance_score * retention

- ``age_days`` 按 ``last_accessed_at`` 算，无值回退 ``created_at``；
- 到期且未复核 → 计入 ``review_due``，**不直接归档**；
- 仅当到期、未复核且 ``effective`` 低于 :data:`DECAY_ARCHIVE_THRESHOLD` 才归档
  （不删除）：``expires_at`` 拨到当前时刻，``current_memory_sql`` 随之判它无效；
- ``PREFERENCE`` / ``RULE`` 不衰减（用户偏好与规则没有「过期」概念）；
- ``importance_score >= 0.9`` 豁免（永久化的门槛要高）；
- 检索命中刷新 ``last_accessed_at``（见 ``repository.touch_memories``），
  「常用的东西自动变重要」由这条热路径完成；
- ``mark_reviewed`` 重置 ``review_after`` / ``last_reviewed_at``，把到期条目
  重新排入下一个复核周期。

去重两档：内容哈希完全一致的重复行确定性合并（保留重要性最高的一条，其余
``superseded_by`` 指向它）；向量索引可用时再做一轮语义近重复合并，同一事实
的不同措辞也能收拢。两档都是幂等操作，中断后重跑不会产生二次副作用。

审计：每次运行写一行 ``memory_consolidate_runs``（处理/合并/衰减/待复核/归档
计数），页面与「上次运行结果」都读它——记忆凭空消失必须有账可查。

``review_due`` 计数在豁免判断之前：偏好 / 规则 / 高重要性条目同样会到期，
只是永远不会被归档。这两件事必须分开统计，否则「列表显示待复核、审计报 0」。

Public API:
    run_consolidation                       执行一次全库盘账（dry_run 支持预演）
    run_consolidation_for_all_workspaces    按工作区逐个盘账（每日 job 用）
    latest_interrupted_run                  读取上次中断的 checkpoint
    list_recent_runs                        最近运行记录（WebUI 用）
    mark_reviewed                           复核一条记忆，重置复核排期
    restore_archived                        把已归档记忆恢复到有效状态
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from loguru import logger

from threadkeep.memory.context import is_manual_note_record
from threadkeep.memory.models import Memory, MemoryType
from threadkeep.memory.provenance import GLOBAL_MEMORY_WORKSPACE_ID
from threadkeep.memory.repository import current_memory_sql, known_workspace_ids

#: effective 低于该值 → 归档。
DECAY_ARCHIVE_THRESHOLD = 0.15

#: 重要性达到该值的条目豁免衰减（永久化门槛要高）。
DECAY_EXEMPT_MIN_IMPORTANCE = 0.9

#: 不参与衰减的类型：用户偏好与规则没有「过期」概念。
DECAY_EXEMPT_TYPES: frozenset[MemoryType] = frozenset(
    {MemoryType.PREFERENCE, MemoryType.RULE}
)

#: engram 式按类型复核周期（天）。到期只是「待复核」，不是失效。
REVIEW_PERIODS_DAYS: dict[MemoryType, int] = {
    MemoryType.PREFERENCE: 90,
    MemoryType.FACT: 180,
    MemoryType.EXPERIENCE: 180,
    MemoryType.SKILL: 180,
    MemoryType.RULE: 365,
    MemoryType.ERROR: 365,
}

#: 留存半衰期（天），与复核周期同量级；huber 曲线在远端转线性避免断崖。
HALF_LIFE_DAYS: dict[MemoryType, int] = dict(REVIEW_PERIODS_DAYS)

#: huber 曲线分段点：t <= delta 走指数，之后转线性。
_HUBER_DELTA = 0.5
#: 线性尾段在 t = tail_end（即 2 倍半衰期）处归零，避免到期即断崖。
_HUBER_TAIL_END = 2.0

#: 每批扫描条数（keyset 分页）。
_SCAN_BATCH = 200

#: 语义近重复的相似度门槛（VectorStore.search 的 score 越高越相似）。
_SEMANTIC_DUP_SCORE = 0.92

#: dry_run 预览里最多列出多少条明细。
_PREVIEW_LIMIT = 50

_RUN_STATUSES = frozenset({"running", "completed", "interrupted", "failed"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _monotonic() -> float:
    """单调时钟的单一入口；测试注入时间推进时只替换这一处。"""
    return time.monotonic()


def days_since_last_access(memory: Memory, *, now: datetime) -> float:
    """距上次访问的天数；无 ``last_accessed_at`` 时按 ``created_at`` 算。"""
    raw = memory.last_accessed_at or memory.created_at
    try:
        then = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return 0.0
    if then.tzinfo is None:
        from datetime import timezone as _tz

        then = then.replace(tzinfo=_tz.utc)
    return max(0.0, (now - then).total_seconds() / 86400)


def retention_huber(age_days: float, half_life_days: float, *, delta: float = _HUBER_DELTA) -> float:
    """Raya 式 huber 留存：前段指数衰减，远端转线性，避免老记忆过早归零。"""
    if half_life_days <= 0:
        return 1.0
    t = max(0.0, age_days) / half_life_days
    if t <= delta:
        return math.exp(-math.log(2.0) * t)
    transition = math.exp(-math.log(2.0) * delta)
    span = max(1e-6, _HUBER_TAIL_END - delta)
    slope = transition / span
    return max(0.0, transition - slope * (t - delta))


def effective_importance(memory: Memory, *, now: datetime) -> float:
    """留存衰减后的有效重要性（只用于生命周期判定，不进检索排序）。"""
    half_life = HALF_LIFE_DAYS.get(memory.type, 180)
    retention = retention_huber(days_since_last_access(memory, now=now), half_life)
    return memory.importance_score * retention


def review_period_days(memory: Memory) -> int:
    return REVIEW_PERIODS_DAYS.get(memory.type, 180)


def schedule_review(memory: Memory, *, now: datetime | None = None) -> str:
    """按类型复核周期算出 ``review_after``（ISO 时间）。

    基点是记忆的**创建时间**而不是当下：老记忆补排期时不能把复核期推到
    未来，否则它们会被当成刚写入、永远等不到复核。``created_at`` 不可解析时
    才退回当前时间。
    """
    base = now or datetime.now(timezone.utc)
    try:
        created = datetime.fromisoformat(memory.created_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        created = base
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (created + timedelta(days=review_period_days(memory))).isoformat()


def apply_review_schedule(conn: sqlite3.Connection, memory_id: str, *, now: str | None = None) -> bool:
    """给一条记忆排上复核期（写入路径调用）。已排过则不动。"""
    now_iso = now or _now_iso()
    row = conn.execute(
        "SELECT type, created_at, review_after FROM memories WHERE id = ?", (memory_id,)
    ).fetchone()
    if row is None:
        return False
    if row["review_after"]:
        return False
    try:
        mtype = MemoryType(row["type"])
    except ValueError:
        mtype = MemoryType.FACT
    period = REVIEW_PERIODS_DAYS.get(mtype, 180)
    base = _parse_now(now_iso)
    conn.execute(
        "UPDATE memories SET review_after = ? WHERE id = ?",
        ((base + timedelta(days=period)).isoformat(), memory_id),
    )
    return True


def review_due(memory: Memory, *, now: datetime) -> bool:
    """是否已到复核期。``review_after`` 为空时按 created_at + 类型周期推导。"""
    raw = memory.review_after
    if not raw:
        try:
            created = datetime.fromisoformat(memory.created_at.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return False
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        due = created + timedelta(days=review_period_days(memory))
        return now >= due
    try:
        due = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return False
    if due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    return now >= due


def mark_reviewed(conn: sqlite3.Connection, memory_id: str, *, now: str | None = None) -> bool:
    """复核一条记忆：重置留存起点，并把 ``review_after`` 排到下一周期。

    ``last_accessed_at`` 一并刷新：复核就是「人确认这条还有效」，等价于一次
    显式引用。只改排期而不动留存起点，会让复核过的条目在下一个周期原样
    再次撞线，用户看到的「复核」就变成了空操作。
    """
    now_iso = now or _now_iso()
    now_dt = _parse_now(now_iso)
    row = conn.execute(
        "SELECT type, created_at, last_accessed_at FROM memories WHERE id = ?", (memory_id,)
    ).fetchone()
    if row is None:
        return False
    try:
        mtype = MemoryType(row["type"])
    except ValueError:
        mtype = MemoryType.FACT
    period = REVIEW_PERIODS_DAYS.get(mtype, 180)
    next_review = (now_dt + timedelta(days=period)).isoformat()
    conn.execute(
        "UPDATE memories SET last_reviewed_at = ?, review_after = ?, last_accessed_at = ? "
        "WHERE id = ?",
        (now_iso, next_review, now_iso, memory_id),
    )
    return True


def restore_archived(
    conn: sqlite3.Connection, memory_id: str, *, now: str | None = None
) -> bool:
    """把一条已归档记忆恢复到有效状态。

    归档本身只做了一件事：把 ``expires_at`` 拨到归档时刻。恢复因此也是纯撤销
    ——清空 ``expires_at``，把 ``decay_archived`` 挪进 ``decay_restored`` 留痕，
    再按 ``mark_reviewed`` 的口径重排周期并重置留存起点。内容、``created_at``
    和 ``updated_at`` 都不动：行从来没有被改写过。

    返回 ``False`` 表示该行不存在；对未归档的行调用是幂等的空操作，仍返回
    ``True``，避免页面上的重复点击报错。
    """
    now_iso = now or _now_iso()
    row = conn.execute(
        "SELECT expires_at, metadata FROM memories WHERE id = ?", (memory_id,)
    ).fetchone()
    if row is None:
        return False
    if not row["expires_at"]:
        return True
    metadata = json.loads(row["metadata"] or "{}")
    archived = metadata.pop("decay_archived", None)
    restored: dict[str, Any] = {"restored_at": now_iso}
    if isinstance(archived, dict):
        restored = {**archived, **restored}
    metadata["decay_restored"] = restored
    conn.execute(
        "UPDATE memories SET expires_at = NULL, metadata = ? WHERE id = ?",
        (json.dumps(metadata, ensure_ascii=False), memory_id),
    )
    return mark_reviewed(conn, memory_id, now=now_iso)


def is_decay_exempt(memory: Memory) -> bool:
    """偏好 / 规则 / 高重要性条目不衰减。"""
    if memory.type in DECAY_EXEMPT_TYPES:
        return True
    return memory.importance_score >= DECAY_EXEMPT_MIN_IMPORTANCE


def is_manual_note_id(memory_id: str) -> bool:
    return is_manual_note_record(memory_id)


@dataclass
class ConsolidationStats:
    """一次盘账的计数。"""

    processed: int = 0
    merged: int = 0
    decayed: int = 0
    review_due: int = 0
    archived: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "processed": self.processed,
            "merged": self.merged,
            "decayed": self.decayed,
            "review_due": self.review_due,
            "archived": self.archived,
        }


@dataclass
class ConsolidationCheckpoint:
    """decay 阶段的续跑指针（keyset 分页坐标）。

    dedup 阶段是幂等全表操作，不设 checkpoint；中断只可能发生在 decay
    阶段，恢复时从 ``(last_created_at, last_id)`` 之后继续。
    """

    last_created_at: str = ""
    last_id: str = ""

    def as_json(self) -> str:
        return json.dumps(
            {"last_created_at": self.last_created_at, "last_id": self.last_id},
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, raw: str | None) -> "ConsolidationCheckpoint":
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
            return cls(
                last_created_at=str(data.get("last_created_at") or ""),
                last_id=str(data.get("last_id") or ""),
            )
        except (ValueError, TypeError):
            return cls()


@dataclass
class ConsolidationReport:
    """一次盘账的完整结果（审计行 + 给页面的摘要共用）。"""

    run_id: str
    status: str = "completed"
    dry_run: bool = False
    stats: ConsolidationStats = field(default_factory=ConsolidationStats)
    checkpoint: ConsolidationCheckpoint = field(default_factory=ConsolidationCheckpoint)
    error: str = ""
    #: dry_run / 审计明细：将归档条目摘要（封顶 _PREVIEW_LIMIT）。
    archived_preview: list[dict[str, Any]] = field(default_factory=list)
    #: dry_run 明细：将合并的重复组（封顶 _PREVIEW_LIMIT）。
    merged_preview: list[dict[str, Any]] = field(default_factory=list)
    #: 语义近重复合并这一步是否真的跑了：``ran`` /
    #: ``skipped:vector_unavailable`` / ``failed:<ExcName>``。向量后端未就绪时
    #: 合并数恒为 0，没有这个状态就分不清「没有重复」和「去重没跑」。
    semantic_dedup: str = ""
    #: 本次真实变更的摘要（供通知渲染）；dry_run 时为空，仅 preview 有内容。
    changes: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> str:
        stats = self.stats
        prefix = "预演（未落库）：" if self.dry_run else ""
        if (
            stats.processed == 0
            and stats.merged == 0
            and stats.decayed == 0
            and stats.review_due == 0
            and stats.archived == 0
        ):
            return prefix + "没有需要处理的记忆"
        parts = [f"处理 {stats.processed} 条"]
        if stats.merged:
            parts.append(f"合并 {stats.merged} 条")
        if stats.decayed:
            parts.append(f"衰减 {stats.decayed} 条")
        if stats.review_due:
            parts.append(f"待复核 {stats.review_due} 条")
        if stats.archived:
            parts.append(f"归档 {stats.archived} 条")
        return prefix + "、".join(parts) + "。"


# ---------------------------------------------------------------------------
# 归档 / 合并的 SQL 动作
# ---------------------------------------------------------------------------


def _log_change(
    conn: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    action: str,
    memory_id: str,
    canonical_id: str = "",
    summary: str = "",
    detail: dict[str, Any] | None = None,
    source: str,
    now: str,
    report: ConsolidationReport | None = None,
) -> None:
    """向 ``memory_change_log`` 追加一条逐条变更流水（供页面/通知追溯）。

    只在真实变更（非 dry_run）时调用；失败仅告警，绝不阻断盘账本身。
    """
    try:
        conn.execute(
            "INSERT INTO memory_change_log "
            "(workspace_id, run_id, action, memory_id, canonical_id, summary, "
            " detail, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                workspace_id, run_id, action, memory_id, canonical_id,
                summary[:160], json.dumps(detail or {}, ensure_ascii=False),
                source, now,
            ),
        )
    except Exception as exc:  # noqa: BLE001 - 审计写失败不该拖垮盘账
        logger.warning("memory_change_log write failed: {!r}", exc)
    if report is not None:
        report.changes.append(
            {
                "action": action,
                "memory_id": memory_id,
                "canonical_id": canonical_id,
                "summary": summary[:160],
            }
        )


def _archive_row(conn: sqlite3.Connection, memory: Memory, *, now: str) -> None:
    """归档：拨 ``expires_at`` 到当前时刻，并在 metadata 里留归档原因。

    ``current_memory_sql`` 用 ``datetime(expires_at) >= datetime('now')`` 判有效，
    拨到 now 之后该行立即从召回/注入/投影消失，但数据本身不删除。
    """
    metadata = dict(memory.metadata)
    metadata["decay_archived"] = {
        "at": now,
        "importance_score": memory.importance_score,
        "effective_importance": round(
            effective_importance(memory, now=_parse_now(now)), 4
        ),
        "days_since_last_access": round(
            days_since_last_access(memory, now=_parse_now(now)), 2
        ),
    }
    # 只拨过期时间：归档是生命周期事件，内容没有变，改 ``updated_at`` 会让
    # 「按更新时间排序」把归档条目顶到最前，看起来像刚被编辑过。
    conn.execute(
        "UPDATE memories SET expires_at = ?, metadata = ? WHERE id = ?",
        (now, json.dumps(metadata, ensure_ascii=False), memory.id),
    )


def restore_legacy_archives(
    database: Any, *, workspace_id: str | None = None, dry_run: bool = False
) -> dict[str, int]:
    """恢复旧版线性衰减误归档的记忆。

    旧规则（``importance - 0.1 × 天数``）在 5–8 天内就会把普通事实归档，
    归档量远超预期。这些行带着旧格式的 ``decay_archived`` 元数据
    （有 ``decay_rate``、没有 ``effective_importance``），据此可以精确识别。

    恢复动作：清空 ``expires_at``，并把归档原因挪进 ``decay_restored``，
    让审计可追溯。数据本身从未被删除，所以恢复是纯撤销。
    """
    stats = {"scanned": 0, "restored": 0}
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT id, metadata FROM memories "
            "WHERE expires_at IS NOT NULL AND expires_at != '' "
            + ("AND workspace_id = ? " if workspace_id else "")
            + "AND (superseded_by IS NULL OR superseded_by = '')",
            (workspace_id,) if workspace_id else (),
        ).fetchall()
        stats["scanned"] = len(rows)
        now = _now_iso()
        for row in rows:
            metadata = json.loads(row["metadata"] or "{}")
            archived = metadata.get("decay_archived")
            if not isinstance(archived, dict):
                continue
            # 新规则的归档元数据带 effective_importance；旧规则没有 → 只恢复旧的。
            if "effective_importance" in archived:
                continue
            stats["restored"] += 1
            if dry_run:
                continue
            metadata.pop("decay_archived", None)
            metadata["decay_restored"] = {**archived, "restored_at": now}
            conn.execute(
                "UPDATE memories SET expires_at = NULL, metadata = ? WHERE id = ?",
                (json.dumps(metadata, ensure_ascii=False), row["id"]),
            )
    return stats


def _supersede_row(
    conn: sqlite3.Connection, memory_id: str, *, canonical_id: str, now: str
) -> None:
    conn.execute(
        "UPDATE memories SET superseded_by = ?, updated_at = ? WHERE id = ?",
        (canonical_id, now, memory_id),
    )


def _parse_now(now_iso: str) -> datetime:
    dt = datetime.fromisoformat(now_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# ---------------------------------------------------------------------------
# 阶段一：规则级去重
# ---------------------------------------------------------------------------


def _dedup_pass(
    conn: sqlite3.Connection,
    *,
    workspace_id: str,
    now: str,
    dry_run: bool,
    stats: ConsolidationStats,
    report: ConsolidationReport,
    run_id: str = "",
    source: str = "cron",
) -> None:
    """内容完全一致的重复行合并到一条 canonical（幂等，重跑无副作用）。"""
    rows = conn.execute(
        f"SELECT {flat_columns()} FROM memories "
        "WHERE workspace_id = ? AND " + current_memory_sql("memories") +
        " AND (superseded_by IS NULL OR superseded_by = '') "
        "ORDER BY created_at ASC, id ASC",
        (workspace_id,),
    ).fetchall()
    memories = [memory_from_row(row) for row in rows]

    groups: dict[str, list[Memory]] = {}
    for memory in memories:
        if is_manual_note_id(memory.id):
            continue
        key = (memory.type.value, (memory.content or "").strip())
        groups.setdefault(key, []).append(memory)

    for members in groups.values():
        if len(members) < 2:
            continue
        # canonical = 重要性最高；平局取最早创建（稳定、可复算）。
        members.sort(
            key=lambda m: (-m.importance_score, m.created_at, m.id)
        )
        canonical, duplicates = members[0], members[1:]
        if not dry_run:
            for duplicate in duplicates:
                _supersede_row(
                    conn, duplicate.id, canonical_id=canonical.id, now=now
                )
                _log_change(
                    conn, workspace_id=workspace_id, run_id=run_id,
                    action="merge", memory_id=duplicate.id,
                    canonical_id=canonical.id, summary=canonical.content or "",
                    detail={"kind": "hash", "type": canonical.type.value},
                    source=source, now=now, report=report,
                )
        stats.merged += len(duplicates)
        if len(report.merged_preview) < _PREVIEW_LIMIT:
            report.merged_preview.append(
                {
                    "canonical": canonical.id,
                    "content": canonical.content[:120],
                    "duplicate_ids": [m.id for m in duplicates],
                }
            )


def _semantic_dedup_pass(
    conn: sqlite3.Connection,
    *,
    workspace_id: str,
    now: str,
    dry_run: bool,
    stats: ConsolidationStats,
    report: ConsolidationReport,
    run_id: str = "",
    source: str = "cron",
) -> str:
    """向量索引可用时的语义近重复合并（同一事实的不同措辞）。

    best-effort：索引未就绪 / 任何异常都跳过，绝不阻断盘账。只在哈希
    去重没动的行里找——完全相同的行上一阶段已经收拢。

    返回这一步的执行状态，写进审计行（见 ``ConsolidationReport.semantic_dedup``）。
    """
    try:
        from threadkeep.memory.vector.indexer import get_active_store

        store = get_active_store()
        if store is None or not store.enabled or not store._ready():  # noqa: SLF001
            return "skipped:vector_unavailable"
    except Exception as exc:  # noqa: BLE001
        return f"failed:{type(exc).__name__}"

    rows = conn.execute(
        f"SELECT {flat_columns()} FROM memories "
        "WHERE workspace_id = ? AND " + current_memory_sql("memories") +
        " AND (superseded_by IS NULL OR superseded_by = '') "
        "ORDER BY created_at ASC, id ASC",
        (workspace_id,),
    ).fetchall()
    memories = [
        memory_from_row(row)
        for row in rows
        if not is_manual_note_id(row["id"])
    ]
    by_id = {m.id: m for m in memories}
    already_merged: set[str] = set()

    for memory in memories:
        if memory.id in already_merged:
            continue
        try:
            matches = store.search(memory.content, limit=4)
        except Exception:  # noqa: BLE001 - 单条嵌入失败不放弃整轮
            continue
        for match_id, score in matches:
            if match_id == memory.id or match_id not in by_id:
                continue
            if match_id in already_merged:
                continue
            if score < _SEMANTIC_DUP_SCORE:
                continue
            other = by_id[match_id]
            if (other.type.value, other.content.strip()) == (
                memory.type.value,
                memory.content.strip(),
            ):
                continue  # 哈希组已处理
            # canonical 取重要性高的那条；平局取更早创建（与哈希去重同规则）。
            canonical, duplicate = (
                (memory, other) if _is_canonical(memory, other) else (other, memory)
            )
            already_merged.add(duplicate.id)
            if not dry_run:
                _supersede_row(conn, duplicate.id, canonical_id=canonical.id, now=now)
                _log_change(
                    conn, workspace_id=workspace_id, run_id=run_id,
                    action="merge", memory_id=duplicate.id,
                    canonical_id=canonical.id, summary=canonical.content or "",
                    detail={"kind": "semantic", "similarity": round(score, 4),
                            "type": canonical.type.value},
                    source=source, now=now, report=report,
                )
            stats.merged += 1
            if len(report.merged_preview) < _PREVIEW_LIMIT:
                report.merged_preview.append(
                    {
                        "canonical": canonical.id,
                        "content": canonical.content[:120],
                        "duplicate_ids": [duplicate.id],
                        "similarity": round(score, 4),
                    }
                )
    return "ran"


def _is_canonical(a: Memory, b: Memory) -> bool:
    """a 是否应成为 canonical：重要性高者优先；平局取更早创建。"""
    if a.importance_score != b.importance_score:
        return a.importance_score > b.importance_score
    return a.created_at <= b.created_at


# ---------------------------------------------------------------------------
# 阶段二：衰减 + 归档（带 checkpoint 续跑）
# ---------------------------------------------------------------------------


def _decay_pass(
    conn: sqlite3.Connection,
    *,
    workspace_id: str,
    now: str,
    now_dt: datetime,
    archive_threshold: float,
    dry_run: bool,
    stats: ConsolidationStats,
    report: ConsolidationReport,
    checkpoint: ConsolidationCheckpoint,
    deadline: float | None,
    run_id: str = "",
    source: str = "cron",
) -> None:
    """扫全库算衰减，低于阈值的归档。keyset 分页，超时从 checkpoint 续跑。"""
    while True:
        if deadline is not None and _monotonic() >= deadline:
            report.status = "interrupted"
            return

        clauses = [
            "workspace_id = ?",
            current_memory_sql("memories"),
            "(superseded_by IS NULL OR superseded_by = '')",
        ]
        params: list[Any] = [workspace_id]
        if checkpoint.last_created_at:
            clauses.append("(created_at > ? OR (created_at = ? AND id > ?))")
            params.extend(
                [checkpoint.last_created_at, checkpoint.last_created_at, checkpoint.last_id]
            )
        rows = conn.execute(
            f"SELECT {flat_columns()} FROM memories WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at ASC, id ASC LIMIT ?",
            [*params, _SCAN_BATCH],
        ).fetchall()
        if not rows:
            return

        for row in rows:
            memory = memory_from_row(row)
            checkpoint.last_created_at, checkpoint.last_id = (
                memory.created_at,
                memory.id,
            )
            if is_manual_note_id(memory.id):
                continue
            stats.processed += 1
            # 到期判定不受豁免影响：偏好 / 规则 / 高重要性条目也会到期，
            # 只是永远不会被归档。早期版本把这一步放在豁免之后，
            # 导致这些条目在列表里显示「待复核」、审计却报 0 条。
            due = review_due(memory, now=now_dt)
            if due:
                stats.review_due += 1
            if is_decay_exempt(memory):
                continue
            effective = effective_importance(memory, now=now_dt)
            if effective < memory.importance_score:
                stats.decayed += 1
            # 到期只是待复核；只有到期且留存跌破阈值才归档。
            if due and effective < archive_threshold:
                stats.archived += 1
                if dry_run:
                    if len(report.archived_preview) < _PREVIEW_LIMIT:
                        report.archived_preview.append(_preview_entry(memory, effective))
                    continue
                _archive_row(conn, memory, now=now)
                _log_change(
                    conn, workspace_id=workspace_id, run_id=run_id,
                    action="archive", memory_id=memory.id,
                    summary=memory.content or "",
                    detail={"importance_score": memory.importance_score,
                            "effective": round(effective, 4),
                            "type": memory.type.value},
                    source=source, now=now, report=report,
                )
                if len(report.archived_preview) < _PREVIEW_LIMIT:
                    report.archived_preview.append(_preview_entry(memory, effective))

        if len(rows) < _SCAN_BATCH:
            return


def _preview_entry(memory: Memory, effective: float) -> dict[str, Any]:
    return {
        "id": memory.id,
        "content": memory.content[:120],
        "importance_score": memory.importance_score,
        "effective": round(effective, 4),
        "type": memory.type.value,
    }


# ---------------------------------------------------------------------------
# 编排入口
# ---------------------------------------------------------------------------


def flat_columns() -> str:
    from threadkeep.memory.repository import _SELECT_MEMORY_COLUMNS  # noqa: SLF001

    return " ".join(_SELECT_MEMORY_COLUMNS.split())


def memory_from_row(row: sqlite3.Row) -> Memory:
    from threadkeep.memory.repository import _row_to_memory  # noqa: SLF001

    return _row_to_memory(row)


def run_consolidation(
    database: Any,
    *,
    workspace_id: str,
    dry_run: bool = False,
    time_budget_seconds: int = 1500,
    archive_threshold: float = DECAY_ARCHIVE_THRESHOLD,
    trigger: str = "cron",
    resume: bool = True,
) -> ConsolidationReport:
    """执行一次全库盘账。

    Args:
        database: :class:`~threadkeep.memory.database.MemoryDatabase`。
        workspace_id: 工作区。
        dry_run: True 时只算不写，报告里给出将归档 / 将合并的明细。
        time_budget_seconds: 时间预算；超时写 checkpoint 中断，下次续跑。
        archive_threshold: 归档阈值（配置可调）。
        trigger: 审计行来源（cron / manual）。
        resume: True 时从上次 interrupted 的 checkpoint 继续。
    """
    run_id = uuid4().hex
    report = ConsolidationReport(run_id=run_id, dry_run=dry_run)
    stats = report.stats
    deadline = (
        _monotonic() + max(30, int(time_budget_seconds))
        if time_budget_seconds > 0
        else None
    )
    started_at = _now_iso()
    now = _now_iso()
    now_dt = _parse_now(now)

    checkpoint = ConsolidationCheckpoint()
    if resume:
        previous = latest_interrupted_run(database, workspace_id)
        if previous is not None:
            checkpoint = ConsolidationCheckpoint.from_json(previous.get("checkpoint"))
            report.checkpoint = checkpoint
            logger.info(
                "memory_consolidate: resuming from checkpoint of run {}",
                previous.get("run_id"),
            )

    try:
        with database.connect() as conn:
            _run_body(
                conn, database=database, workspace_id=workspace_id,
                report=report, stats=stats, checkpoint=checkpoint,
                dry_run=dry_run, archive_threshold=archive_threshold,
                trigger=trigger, run_id=run_id, started_at=started_at,
                now=now, now_dt=now_dt, deadline=deadline,
            )
    except Exception as exc:  # noqa: BLE001
        report.status = "failed"
        report.error = str(exc)
        logger.exception("memory_consolidate run failed")
    return report


def run_consolidation_for_all_workspaces(
    database: Any,
    *,
    workspace_ids: Iterable[str] | None = None,
    include_global: bool = True,
    dry_run: bool = False,
    time_budget_seconds: int = 1500,
    archive_threshold: float = DECAY_ARCHIVE_THRESHOLD,
    trigger: str = "cron",
    resume: bool = True,
) -> list[tuple[str, ConsolidationReport]]:
    """按工作区逐个盘账，返回 ``(workspace_id, report)`` 列表。

    不传 ``workspace_ids`` 时取库内已出现过的全部工作区键，并按需补上全局
    ``"default"``。总时间预算在本次涉及的工作区之间均分（每个不低于 30 秒，
    与 ``run_consolidation`` 的下限一致），避免工作区一多就整体超时。
    """
    if workspace_ids is None:
        with database.connect() as conn:
            resolved = set(known_workspace_ids(conn))
    else:
        resolved = {ws for ws in workspace_ids if ws}
    if include_global:
        resolved.add(GLOBAL_MEMORY_WORKSPACE_ID)

    ordered = sorted(resolved)
    if not ordered:
        return []
    per_workspace_budget = (
        max(30, int(time_budget_seconds) // len(ordered))
        if time_budget_seconds > 0
        else 0
    )

    results: list[tuple[str, ConsolidationReport]] = []
    for workspace_id in ordered:
        report = run_consolidation(
            database,
            workspace_id=workspace_id,
            dry_run=dry_run,
            time_budget_seconds=per_workspace_budget,
            archive_threshold=archive_threshold,
            trigger=trigger,
            resume=resume,
        )
        results.append((workspace_id, report))
    return results


def _run_body(
    conn: sqlite3.Connection,
    *,
    database: Any,
    workspace_id: str,
    report: ConsolidationReport,
    stats: ConsolidationStats,
    checkpoint: ConsolidationCheckpoint,
    dry_run: bool,
    archive_threshold: float,
    trigger: str,
    run_id: str,
    started_at: str,
    now: str,
    now_dt: datetime,
    deadline: float | None,
) -> None:
    _begin_run_row(
        conn, run_id=run_id, workspace_id=workspace_id, trigger=trigger,
        dry_run=dry_run, started_at=started_at,
    )
    _dedup_pass(
        conn, workspace_id=workspace_id, now=now, dry_run=dry_run,
        stats=stats, report=report, run_id=run_id, source=trigger,
    )
    report.semantic_dedup = _semantic_dedup_pass(
        conn, workspace_id=workspace_id, now=now, dry_run=dry_run,
        stats=stats, report=report, run_id=run_id, source=trigger,
    )
    _decay_pass(
        conn, workspace_id=workspace_id, now=now, now_dt=now_dt,
        archive_threshold=archive_threshold, dry_run=dry_run,
        stats=stats, report=report, checkpoint=checkpoint, deadline=deadline,
        run_id=run_id, source=trigger,
    )
    if dry_run:
        # 预演的全部数据写入就地回滚；审计行是 _begin 阶段单独提交的，
        # 回滚不影响它，随后仍可更新出 dry_run 的统计。
        conn.rollback()
    report.checkpoint = (
        ConsolidationCheckpoint() if report.status != "interrupted" else checkpoint
    )
    _finish_run_row(
        conn,
        run_id=run_id,
        status=report.status,
        stats=stats,
        checkpoint=report.checkpoint,
        error=report.error,
        semantic_dedup=report.semantic_dedup,
    )


# ---------------------------------------------------------------------------
# 审计行（memory_consolidate_runs）
# ---------------------------------------------------------------------------


def _begin_run_row(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    workspace_id: str,
    trigger: str,
    dry_run: bool,
    started_at: str,
) -> None:
    try:
        conn.execute(
            "INSERT INTO memory_consolidate_runs "
            "(run_id, workspace_id, trigger, status, dry_run, started_at) "
            "VALUES (?, ?, ?, 'running', ?, ?)",
            (run_id, workspace_id, trigger, 1 if dry_run else 0, started_at),
        )
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - 审计失败不阻断盘账
        logger.warning("memory_consolidate audit begin failed: {!r}", exc)


def _finish_run_row(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    status: str,
    stats: ConsolidationStats,
    checkpoint: ConsolidationCheckpoint,
    error: str,
    semantic_dedup: str = "",
) -> None:
    if status not in _RUN_STATUSES:
        status = "failed"
    try:
        conn.execute(
            "UPDATE memory_consolidate_runs SET status = ?, processed = ?, merged = ?, "
            "decayed = ?, review_due = ?, archived = ?, checkpoint = ?, error = ?, semantic_dedup = ?, "
            "finished_at = ? WHERE run_id = ?",
            (
                status,
                stats.processed,
                stats.merged,
                stats.decayed,
                stats.review_due,
                stats.archived,
                checkpoint.as_json() if status == "interrupted" else "",
                error[:2000],
                semantic_dedup[:120],
                _now_iso(),
                run_id,
            ),
        )
        # 数据写入在 dry_run 时已于调用方回滚；这里只剩审计行的更新，统一提交。
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory_consolidate audit finish failed: {!r}", exc)


def latest_interrupted_run(database: Any, workspace_id: str) -> dict[str, Any] | None:
    """该 workspace 最近一次**尚未被完成运行覆盖**的 interrupted 运行。

    只取最近一次 completed 之后的中断行：续跑完成后再下一轮不能再回到旧
    checkpoint，否则每次都会从同一个半路位置重扫。
    """
    try:
        with database.connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM memory_consolidate_runs WHERE workspace_id = ? "
                "AND status = 'interrupted' AND started_at > COALESCE(("
                "  SELECT MAX(started_at) FROM memory_consolidate_runs "
                "  WHERE workspace_id = ? AND status = 'completed'"
                "), '') ORDER BY started_at DESC LIMIT 1",
                (workspace_id, workspace_id),
            ).fetchone()
        return dict(row) if row else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory_consolidate latest_interrupted_run failed: {!r}", exc)
        return None


def list_recent_runs(
    database: Any,
    workspace_id: str,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """最近的盘账运行记录（新的在前），供自动化页展示。"""
    try:
        with database.connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM memory_consolidate_runs WHERE workspace_id = ? "
                "ORDER BY started_at DESC LIMIT ?",
                (workspace_id, int(limit)),
            ).fetchall()
        return [dict(row) for row in rows]
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory_consolidate list_recent_runs failed: {!r}", exc)
        return []


__all__ = [
    "ConsolidationCheckpoint",
    "ConsolidationReport",
    "ConsolidationStats",
    "DECAY_ARCHIVE_THRESHOLD",
    "DECAY_EXEMPT_MIN_IMPORTANCE",
    "DECAY_EXEMPT_TYPES",
    "HALF_LIFE_DAYS",
    "REVIEW_PERIODS_DAYS",
    "apply_review_schedule",
    "days_since_last_access",
    "effective_importance",
    "is_decay_exempt",
    "latest_interrupted_run",
    "list_recent_runs",
    "mark_reviewed",
    "restore_archived",
    "retention_huber",
    "review_due",
    "review_period_days",
    "run_consolidation",
    "schedule_review",
]
