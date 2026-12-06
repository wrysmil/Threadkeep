"""SQLite CRUD 操作：memories / episodes / scratchpad。

Public API surface (all take a sqlite3.Connection as first arg):
    memories:
        add_memory, get_memory, list_memories, search_memories,
        update_memory, delete_memory
    episodes:
        add_episode, get_episode, list_episodes, list_episodes_by_session,
        update_episode, delete_episode
    scratchpad:
        upsert_scratchpad, get_scratchpad
    runtime_memory:
        add_runtime_memory, list_runtime_memory, update_runtime_memory,
        delete_runtime_memory
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from loguru import logger

from threadkeep.memory.models import (
    Episode,
    EpisodeOutcome,
    EpisodeSource,
    ExtractionState,
    Memory,
    MemoryPriority,
    MemoryType,
    RuntimeMemoryEntry,
    RuntimeMemoryImportance,
    RuntimeMemoryTarget,
    ScratchpadEntry,
)

# ---------- memories ----------

#: ``count_semantic_matches_unfiltered`` 的计数上限。诊断只关心「有没有匹配上」，
#: 封顶避免宽泛词（如单字）触发全表扫描。
_MATCH_COUNT_CAP = 500

#: CJK fallback is deliberately conservative: only emit 4-character windows
#: from long uninterrupted Chinese runs. Short standalone terms (2-4 chars,
#: often separated by spaces/punctuation) are kept whole. This avoids the
#: noisy 2-char fragments that made the older query decomposer unreliable.
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}")
_CJK_FALLBACK_NGRAM = 4
_CJK_FALLBACK_MAX_TERMS = 48
_LEXICAL_MAX_QUERY_CHARS = 200
_LEXICAL_LIKE_MAX_TERMS = 8
#: BM25 列权重，顺序与 ``memories_fts`` 的列一致：content / subject / predicate / tags。
#: 结构化字段短、信号密度高，命中一次基本可判定相关；正文长，容易靠词频抬分。
#: 评测脚本通过改写这个元组做权重消融，读取发生在每次查询内，改完立即生效。
_LEXICAL_BM25_WEIGHTS: tuple[float, float, float, float] = (1.0, 3.0, 3.0, 2.0)

_INSERT_MEMORY_SQL = """
    INSERT INTO memories (
        id, content, type, priority, source,
        importance_score, access_count, tags, subject, predicate,
        confidence, decay_rate, expires_at, last_accessed_at,
        review_after, last_reviewed_at,
        superseded_by, source_episode_id,
        scope, scope_owner, agent_id, user_id, workspace_id, metadata,
        created_at, updated_at
    ) VALUES (
        :id, :content, :type, :priority, :source,
        :importance_score, :access_count, :tags, :subject, :predicate,
        :confidence, :decay_rate, :expires_at, :last_accessed_at,
        :review_after, :last_reviewed_at,
        :superseded_by, :source_episode_id,
        :scope, :scope_owner, :agent_id, :user_id, :workspace_id, :metadata,
        :created_at, :updated_at
    )
"""


def add_memory(conn: sqlite3.Connection, memory: Memory) -> None:
    """插入一条 memory 行。

    写入即排上第一次复核期（``review_after``）：engram 式生命周期要求每条记忆
    都有明确的复核日期，否则盘账只能靠 ``created_at`` 兜底推算，编辑过的时间
    会让复核期漂移。
    """
    if not memory.review_after:
        from threadkeep.memory.decay import schedule_review

        memory.review_after = schedule_review(memory)
    conn.execute(_INSERT_MEMORY_SQL, memory.to_row())


_SELECT_MEMORY_COLUMNS = """
    id, content, type, priority, source,
    importance_score, access_count, tags, subject, predicate,
    confidence, decay_rate, expires_at, last_accessed_at,
    review_after, last_reviewed_at,
    superseded_by, source_episode_id,
    scope, scope_owner, agent_id, user_id, workspace_id, metadata,
    created_at, updated_at
"""


def _row_to_memory(row: sqlite3.Row) -> Memory:
    return Memory(
        id=row['id'],
        content=row['content'],
        created_at=row['created_at'],
        updated_at=row['updated_at'],
        type=MemoryType(row['type']),
        priority=MemoryPriority(row['priority']),
        source=row['source'],
        importance_score=row['importance_score'],
        access_count=row['access_count'],
        tags=json.loads(row['tags']) if row['tags'] else [],
        subject=row['subject'],
        predicate=row['predicate'],
        confidence=row['confidence'],
        decay_rate=row['decay_rate'],
        expires_at=row['expires_at'],
        last_accessed_at=row['last_accessed_at'],
        review_after=row['review_after'] if 'review_after' in row.keys() else None,
        last_reviewed_at=row['last_reviewed_at'] if 'last_reviewed_at' in row.keys() else None,
        superseded_by=row['superseded_by'],
        source_episode_id=row['source_episode_id'],
        scope=row['scope'],
        scope_owner=row['scope_owner'],
        agent_id=row['agent_id'],
        user_id=row['user_id'],
        workspace_id=row['workspace_id'],
        metadata=json.loads(row['metadata']) if row['metadata'] else {},
    )


def get_memory(conn: sqlite3.Connection, memory_id: str) -> Memory | None:
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    row = conn.execute(
        f"SELECT {flat} FROM memories WHERE id = ?",
        (memory_id,),
    ).fetchone()
    return _row_to_memory(row) if row else None


def current_memory_sql(column: str = "memories") -> str:
    """一条事实「仍有效」的统一 SQL 谓词（契约 §3）。

    列级只有两条：未被替代（``superseded_by`` 为空）、未过期（``expires_at``
    为空或仍晚于当前时间）。作用域可见由 ``_workspace_ids_condition`` 负责，
    未删除由行存在性（JOIN / ``get_memory``）负责。

    SQL 候选（``search_semantic_scored`` / ``list_recent_memories``）与向量回表
    （``get_current_memory``）都复用这一处，禁止另写一套有效性判定。
    """
    return (
        f"({column}.superseded_by IS NULL OR {column}.superseded_by = '')"
        f" AND ({column}.expires_at IS NULL OR {column}.expires_at = ''"
        f" OR julianday({column}.expires_at) > julianday('now'))"
    )


def get_current_memory(
    conn: sqlite3.Connection,
    memory_id: str,
    *,
    workspace_ids: Sequence[str] | None = None,
    type: MemoryType | None = None,
    include_inactive: bool = False,
) -> Memory | None:
    """按 id 取一条**当前有效**事实；``include_inactive=True`` 供管理查询显式放开。

    向量命中的 id 没有走主干 SQL，回表时用它一次拿到「未删除 + 可见 + 有效」，
    与 SQL 候选使用同一语义（契约 §3）。
    """
    clauses = ["id = ?"]
    params: list[Any] = [memory_id]
    condition, condition_params = _workspace_ids_condition("workspace_id", workspace_ids)
    if condition:
        clauses.append(condition)
        params.extend(condition_params)
    if type is not None:
        clauses.append("type = ?")
        params.append(type.value)
    if not include_inactive:
        clauses.append(current_memory_sql("memories"))
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    row = conn.execute(
        f"SELECT {flat} FROM memories WHERE {' AND '.join(clauses)}",
        params,
    ).fetchone()
    return _row_to_memory(row) if row else None


def get_current_memories(
    conn: sqlite3.Connection,
    memory_ids: Sequence[str],
    *,
    workspace_ids: Sequence[str] | None = None,
    type: MemoryType | None = None,
    include_inactive: bool = False,
) -> list[Memory]:
    """Batch variant of :func:`get_current_memory` for vector candidate checks."""
    ids = list(dict.fromkeys(str(memory_id) for memory_id in memory_ids if memory_id))
    if not ids:
        return []
    clauses: list[str] = []
    params: list[Any] = list(ids)
    condition, condition_params = _workspace_ids_condition("m.workspace_id", workspace_ids)
    if condition:
        clauses.append(condition)
        params.extend(condition_params)
    if type is not None:
        clauses.append("m.type = ?")
        params.append(type.value)
    if not include_inactive:
        clauses.append(current_memory_sql("m"))
    flat = ", ".join(f"m.{column.strip()}" for column in _SELECT_MEMORY_COLUMNS.split(","))
    id_values = ", ".join("(?)" for _ in ids)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    # Drive the lookup by the small ID list. A type index may cover most memories.
    rows = conn.execute(
        f"WITH candidates(id) AS (VALUES {id_values}) "
        f"SELECT {flat} FROM candidates CROSS JOIN memories m ON m.id = candidates.id{where}",
        params,
    ).fetchall()
    return [_row_to_memory(row) for row in rows]


def _workspace_ids_condition(
    column: str, workspace_ids: Sequence[str] | None
) -> tuple[str, list[Any]]:
    """可见集合 → (SQL 条件, 参数)。

    ``None`` 表示不过滤（管理面 / 全量读）；空元组表示"什么都看不到"，必须返回
    恒假条件而不是退化成不过滤——否则会泄漏其他工作区的记忆。
    """
    if workspace_ids is None:
        return "", []
    ids = [str(item) for item in workspace_ids if str(item)]
    if not ids:
        return "0 = 1", []
    placeholders = ", ".join("?" for _ in ids)
    return f"{column} IN ({placeholders})", ids


def list_memories(
    conn: sqlite3.Connection,
    *,
    type: MemoryType | None = None,
    workspace_id: str | None = None,
    workspace_ids: Sequence[str] | None = None,
    order_by: Literal["created", "importance"] = "created",
    limit: int | None = None,
    scope: str | None = None,
    min_importance: float | None = None,
    include_inactive: bool = True,
) -> list[Memory]:
    """管理面列事实：默认**包含**失效记录（契约 §3 的显式 include_inactive）。

    自动召回不使用本函数——它走 ``search_semantic_scored`` /
    ``list_recent_memories``，那里默认只返回当前有效事实。
    """
    clauses: list[str] = []
    params: list[Any] = []
    if type is not None:
        clauses.append("type = ?")
        params.append(type.value)
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    condition, condition_params = _workspace_ids_condition("workspace_id", workspace_ids)
    if condition:
        clauses.append(condition)
        params.extend(condition_params)
    if scope is not None:
        clauses.append("scope = ?")
        params.append(scope)
    if min_importance is not None:
        clauses.append("importance_score >= ?")
        params.append(min_importance)
    if not include_inactive:
        clauses.append(current_memory_sql("memories"))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    order_sql = {
        "created": "created_at DESC",
        "importance": "importance_score DESC",
    }[order_by]
    limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    sql = (
        f"SELECT {flat} FROM memories "
        f"{where} ORDER BY {order_sql}{limit_sql}"
    )
    rows = conn.execute(sql, params).fetchall()
    return [_row_to_memory(r) for r in rows]


def list_memories_by_session(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    workspace_ids: Sequence[str] | None = None,
    limit: int = 20,
) -> list[Memory]:
    """按抽取来源会话反查记忆（``metadata.provenance.session_id``）。

    与 episode 的 ``linked_memory_ids`` 互补：那条链路依赖 LLM 是否填了
    subject，历史数据普遍为空；``provenance.session_id`` 由抽取器直接写入，
    是「这条记忆由哪次会话产出」的可靠依据。

    代价：``metadata`` 上的 JSON 路径无索引 → 全表扫。只在打开工作台时触发
    一次（不是每轮检索），memories 量级下可接受；上万行需加表达式索引。
    """
    condition, condition_params = _workspace_ids_condition("workspace_id", workspace_ids)
    clauses = ["json_extract(metadata, '$.provenance.session_id') = ?"]
    params: list[Any] = [session_id]
    if condition:
        clauses.append(condition)
        params.extend(condition_params)
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    sql = (
        f"SELECT {flat} FROM memories WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC LIMIT ?"
    )
    rows = conn.execute(sql, [*params, int(limit)]).fetchall()
    return [_row_to_memory(r) for r in rows]


def delete_memory(conn: sqlite3.Connection, memory_id: str) -> None:
    conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))


def log_memory_deleted(
    conn: sqlite3.Connection,
    memory: "Memory",
    *,
    source: str,
    workspace_id: str | None = None,
    now: str | None = None,
) -> None:
    """在物理删除前记一条 ``memory_change_log``（delete），让删除有迹可循。

    删除是唯一会「真的消失」的动作，其它（合并/归档）都留了可恢复痕迹，
    因此删除必须单独留流水。写失败只告警，不阻断删除本身。
    """
    import json
    from datetime import datetime, timezone

    from loguru import logger

    ts = now or datetime.now(timezone.utc).isoformat()
    ws = workspace_id or getattr(memory, "workspace_id", "") or "default"
    try:
        conn.execute(
            "INSERT INTO memory_change_log "
            "(workspace_id, run_id, action, memory_id, canonical_id, summary, "
            " detail, source, created_at) "
            "VALUES (?, '', 'delete', ?, '', ?, ?, ?, ?)",
            (
                ws, memory.id, (memory.content or "")[:160],
                json.dumps(
                    {"type": getattr(getattr(memory, "type", None), "value", "")},
                    ensure_ascii=False,
                ),
                source, ts,
            ),
        )
    except Exception as exc:  # noqa: BLE001 - 审计写失败不该阻断删除
        logger.warning("memory_change_log delete write failed: {!r}", exc)


def touch_memories(conn: sqlite3.Connection, memory_ids: Sequence[str]) -> int:
    """检索命中即刷新 ``last_accessed_at`` 并累加 ``access_count``。

    这是「常用的东西自动变重要」的热路径：衰减（``decay.py``）按
    ``last_accessed_at`` 算 ``days_since_last_access``，被召回的条目因此
    自动远离归档线。批量单条 UPDATE，命中集通常 ≤ 10 条，开销可忽略。
    """
    ids = [mid for mid in memory_ids if mid]
    if not ids:
        return 0
    now = _now_iso()
    updated = 0
    for memory_id in ids:
        cur = conn.execute(
            "UPDATE memories SET last_accessed_at = ?, "
            "access_count = access_count + 1 WHERE id = ?",
            (now, memory_id),
        )
        updated += cur.rowcount if cur.rowcount > 0 else 0
    return updated


def update_memory_source_episode(
    conn: sqlite3.Connection,
    memory_id: str,
    episode_id: str,
) -> None:
    """反向回填：将 ``Memory.source_episode_id`` 设置为本次 episode 的 id。

    FIX-6 Rev-M-4：阶段 4a 先写 memory 再写 episode，episode 才知道 linked_memory_ids；
    反向回填在 episode 写入成功后逐条把 source_episode_id 写回对应 memory，
    让任一 memory 行都能反查来源 episode。无行被更新（如 memory_id 不存在）时
    ``rowcount == 0``，调用方负责记录 / 忽略。
    """
    cur = conn.execute(
        "UPDATE memories SET source_episode_id = ? WHERE id = ?",
        (episode_id, memory_id),
    )
    if cur.rowcount == 0:
        raise KeyError(f"memory not found: {memory_id}")


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def update_memory(
    conn: sqlite3.Connection,
    memory_id: str,
    *,
    content: str | None = None,
    type: MemoryType | None = None,
    priority: MemoryPriority | None = None,
    importance_score: float | None = None,
    tags: list[str] | None = None,
    subject: str | None = None,
    predicate: str | None = None,
    confidence: float | None = None,
    decay_rate: float | None = None,
    expires_at: str | None = None,
    metadata: dict[str, Any] | None = None,
    workspace_id: str | None = None,
) -> None:
    """Partially update a memory row by id.

    FTS5 triggers keep ``memories_fts`` in sync. Raises ``KeyError`` if the
    row does not exist.
    """
    sets: list[str] = []
    params: list[Any] = []
    now = _now_iso()
    field_map: dict[str, Any] = {
        "content": content,
        "type": type.value if isinstance(type, MemoryType) else type,
        "priority": priority.value if isinstance(priority, MemoryPriority) else priority,
        "importance_score": importance_score,
        "tags": json.dumps(tags, ensure_ascii=False) if tags is not None else None,
        "subject": subject,
        "predicate": predicate,
        "confidence": confidence,
        "decay_rate": decay_rate,
        "expires_at": expires_at,
        "metadata": json.dumps(metadata, ensure_ascii=False) if metadata is not None else None,
    }
    for column, value in field_map.items():
        if value is None:
            continue
        sets.append(f"{column} = ?")
        params.append(value)
    if workspace_id is not None:
        sets.append("workspace_id = ?")
        params.append(workspace_id)
    sets.append("updated_at = ?")
    params.append(now)
    params.append(memory_id)
    cur = conn.execute(
        f"UPDATE memories SET {', '.join(sets)} WHERE id = ?",
        params,
    )
    if cur.rowcount == 0:
        raise KeyError(f"memory not found: {memory_id}")


def find_memory_by_subject_predicate(
    conn: sqlite3.Connection,
    subject: str,
    predicate: str,
    *,
    workspace_id: str | None = None,
) -> Memory | None:
    """按 ``subject`` + ``predicate`` 精确查找一条记忆（S3 画像增量合并用）。

    两者任一为空直接返回 ``None``：空 subject/predicate 不具备合并语义，
    必须退化为新建，否则会把互不相关的记忆误判为「同一条」。
    """
    rows = list_memories_by_subject_predicate(
        conn, subject, predicate, workspace_id=workspace_id, limit=1
    )
    return rows[0] if rows else None


def list_memories_by_subject_predicate(
    conn: sqlite3.Connection,
    subject: str,
    predicate: str,
    *,
    workspace_id: str | None = None,
    limit: int | None = None,
) -> list[Memory]:
    """按 ``subject`` + ``predicate`` 取同属性候选（写入决策表用）。

    写入决策要区分「目标唯一」与「多值并存」，因此必须能拿到全部候选项；
    ``find_memory_by_subject_predicate`` 只取第一条，保留作兼容入口。
    """
    if not subject or not predicate:
        return []
    clauses = ["subject = ?", "predicate = ?"]
    params: list[Any] = [subject, predicate]
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
    sql = (
        f"SELECT {flat} FROM memories WHERE {' AND '.join(clauses)} "
        f"ORDER BY created_at DESC{limit_sql}"
    )
    rows = conn.execute(sql, params).fetchall()
    return [_row_to_memory(r) for r in rows]


def find_memories_by_content(
    conn: sqlite3.Connection,
    content: str,
    *,
    workspace_id: str | None = None,
) -> list[Memory]:
    """按 ``content`` 精确取候选（幂等判定：同内容+同属性不新增）。"""
    if not content:
        return []
    clauses = ["content = ?"]
    params: list[Any] = [content]
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    sql = f"SELECT {flat} FROM memories WHERE {' AND '.join(clauses)}"
    rows = conn.execute(sql, params).fetchall()
    return [_row_to_memory(r) for r in rows]


def find_memory_by_evidence_key(
    conn: sqlite3.Connection,
    evidence_key: str,
    *,
    workspace_id: str | None = None,
) -> Memory | None:
    """按 ``metadata.evidence_keys`` 反查一条记忆（upsert-by-evidence 幂等键）。"""
    if not evidence_key:
        return None
    clauses = [
        "EXISTS (SELECT 1 FROM json_each(memories.metadata, '$.evidence_keys') "
        "WHERE json_each.value = ?)"
    ]
    params: list[Any] = [evidence_key]
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    sql = (
        f"SELECT {flat} FROM memories WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC LIMIT 1"
    )
    row = conn.execute(sql, params).fetchone()
    return _row_to_memory(row) if row is not None else None


# ---------- 证据抑制（契约 §3：遗忘后旧证据不得复活） ----------


def is_evidence_suppressed(
    conn: sqlite3.Connection,
    *,
    workspace_id: str,
    evidence_key: str,
) -> bool:
    if not evidence_key:
        return False
    row = conn.execute(
        "SELECT 1 FROM memory_evidence_suppressions "
        "WHERE workspace_id = ? AND evidence_key = ? LIMIT 1",
        (workspace_id, evidence_key),
    ).fetchone()
    return row is not None


def register_evidence_suppression(
    conn: sqlite3.Connection,
    *,
    workspace_id: str,
    evidence_key: str,
    memory_id: str = "",
    summary: str = "",
    forgotten_at: str,
) -> None:
    """登记被遗忘的证据键；重复登记保持首次时间（幂等）。

    ``summary`` 只存内容指纹等最小必要信息，不保存被遗忘正文。
    """
    if not evidence_key:
        return
    conn.execute(
        "INSERT INTO memory_evidence_suppressions "
        "(workspace_id, evidence_key, memory_id, summary, forgotten_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(workspace_id, evidence_key) DO NOTHING",
        (workspace_id, evidence_key, memory_id, summary, forgotten_at),
    )


# ---------- episodes ----------

_INSERT_EPISODE_SQL = """
    INSERT INTO episodes (
        id, session_id, summary, goal, outcome, source,
        started_at, ended_at,
        action_nodes, entities, tools_used, linked_memory_ids, tags,
        importance_score, access_count,
        compaction_checkpoint_id, workspace_snapshot_id, workspace_id, metadata
    ) VALUES (
        :id, :session_id, :summary, :goal, :outcome, :source,
        :started_at, :ended_at,
        :action_nodes, :entities, :tools_used, :linked_memory_ids, :tags,
        :importance_score, :access_count,
        :compaction_checkpoint_id, :workspace_snapshot_id, :workspace_id, :metadata
    )
"""


def add_episode(conn: sqlite3.Connection, episode: Episode) -> None:
    conn.execute(_INSERT_EPISODE_SQL, episode.to_row())


_SELECT_EPISODE_COLUMNS = """
    id, session_id, summary, goal, outcome, source,
    started_at, ended_at,
    action_nodes, entities, tools_used, linked_memory_ids, tags,
    importance_score, access_count,
    compaction_checkpoint_id, workspace_snapshot_id, workspace_id, metadata
"""


def _row_to_episode(row: sqlite3.Row) -> Episode:
    return Episode(
        id=row['id'],
        session_id=row['session_id'],
        summary=row['summary'],
        started_at=row['started_at'],
        ended_at=row['ended_at'],
        goal=row['goal'],
        outcome=EpisodeOutcome(row['outcome']),
        source=EpisodeSource(row['source']),
        action_nodes=json.loads(row['action_nodes']) if row['action_nodes'] else [],
        entities=json.loads(row['entities']) if row['entities'] else [],
        tools_used=json.loads(row['tools_used']) if row['tools_used'] else [],
        linked_memory_ids=json.loads(row['linked_memory_ids']) if row['linked_memory_ids'] else [],
        tags=json.loads(row['tags']) if row['tags'] else [],
        importance_score=row['importance_score'],
        access_count=row['access_count'],
        compaction_checkpoint_id=row['compaction_checkpoint_id'],
        workspace_snapshot_id=row['workspace_snapshot_id'],
        workspace_id=row['workspace_id'],
        metadata=json.loads(row['metadata']) if row['metadata'] else {},
    )


def get_episode(conn: sqlite3.Connection, episode_id: str) -> Episode | None:
    flat = " ".join(_SELECT_EPISODE_COLUMNS.split())
    row = conn.execute(
        f"SELECT {flat} FROM episodes WHERE id = ?",
        (episode_id,),
    ).fetchone()
    return _row_to_episode(row) if row else None


def list_episodes_by_session(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    limit: int | None = None,
) -> list[Episode]:
    flat = " ".join(_SELECT_EPISODE_COLUMNS.split())
    limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
    sql = (
        f"SELECT {flat} FROM episodes "
        f"WHERE session_id = ? "
        f"ORDER BY started_at DESC{limit_sql}"
    )
    rows = conn.execute(sql, (session_id,)).fetchall()
    return [_row_to_episode(r) for r in rows]


def list_episodes(
    conn: sqlite3.Connection,
    *,
    session_id: str | None = None,
    workspace_ids: Sequence[str] | None = None,
    limit: int | None = None,
) -> list[Episode]:
    """List episodes, most recent first. Optionally filter by session_id."""
    flat = " ".join(_SELECT_EPISODE_COLUMNS.split())
    clauses: list[str] = []
    params: list[Any] = []
    if session_id is not None:
        clauses.append("session_id = ?")
        params.append(session_id)
    condition, condition_params = _workspace_ids_condition("workspace_id", workspace_ids)
    if condition:
        clauses.append(condition)
        params.extend(condition_params)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
    sql = (
        f"SELECT {flat} FROM episodes {where} "
        f"ORDER BY started_at DESC{limit_sql}"
    )
    rows = conn.execute(sql, params).fetchall()
    return [_row_to_episode(r) for r in rows]


def update_episode(
    conn: sqlite3.Connection,
    episode_id: str,
    *,
    summary: str | None = None,
    goal: str | None = None,
    outcome: EpisodeOutcome | None = None,
    tags: list[str] | None = None,
    importance_score: float | None = None,
) -> None:
    """Partially update an episode row by id. Raises KeyError if missing."""
    sets: list[str] = []
    params: list[Any] = []
    field_map: dict[str, Any] = {
        "summary": summary,
        "goal": goal,
        "outcome": outcome.value if isinstance(outcome, EpisodeOutcome) else outcome,
        "tags": json.dumps(tags, ensure_ascii=False) if tags is not None else None,
        "importance_score": importance_score,
    }
    for column, value in field_map.items():
        if value is None:
            continue
        sets.append(f"{column} = ?")
        params.append(value)
    if not sets:
        return
    params.append(episode_id)
    cur = conn.execute(
        f"UPDATE episodes SET {', '.join(sets)} WHERE id = ?",
        params,
    )
    if cur.rowcount == 0:
        raise KeyError(f"episode not found: {episode_id}")


def delete_episode(conn: sqlite3.Connection, episode_id: str) -> None:
    cur = conn.execute("DELETE FROM episodes WHERE id = ?", (episode_id,))
    if cur.rowcount == 0:
        raise KeyError(f"episode not found: {episode_id}")


# ---------- scratchpad ----------

_UPSERT_SCRATCHPAD_SQL = """
    INSERT INTO scratchpad (
        user_id, workspace_id, content,
        active_projects, current_focus, open_questions, next_steps,
        updated_at
    ) VALUES (
        :user_id, :workspace_id, :content,
        :active_projects, :current_focus, :open_questions, :next_steps,
        :updated_at
    )
    ON CONFLICT (user_id, workspace_id) DO UPDATE SET
        content = excluded.content,
        active_projects = excluded.active_projects,
        current_focus = excluded.current_focus,
        open_questions = excluded.open_questions,
        next_steps = excluded.next_steps,
        updated_at = excluded.updated_at
"""


def upsert_scratchpad(conn: sqlite3.Connection, entry: ScratchpadEntry) -> None:
    conn.execute(_UPSERT_SCRATCHPAD_SQL, entry.to_row())


def get_scratchpad(
    conn: sqlite3.Connection,
    user_id: str,
    workspace_id: str,
) -> ScratchpadEntry | None:
    row = conn.execute(
        "SELECT * FROM scratchpad WHERE user_id = ? AND workspace_id = ?",
        (user_id, workspace_id),
    ).fetchone()
    if row is None:
        return None
    return ScratchpadEntry(
        user_id=row['user_id'],
        workspace_id=row['workspace_id'],
        updated_at=row['updated_at'],
        content=row['content'],
        active_projects=json.loads(row['active_projects']) if row['active_projects'] else [],
        current_focus=row['current_focus'],
        open_questions=json.loads(row['open_questions']) if row['open_questions'] else [],
        next_steps=json.loads(row['next_steps']) if row['next_steps'] else [],
    )


# ---------- search ----------

def search_memories(
    conn: sqlite3.Connection,
    query: str,
    *,
    type: MemoryType | None = None,
    workspace_id: str | None = None,
    workspace_ids: Sequence[str] | None = None,
    limit: int | None = None,
    include_inactive: bool = True,
) -> list[Memory]:
    """FTS5 全文检索 memories（管理面：默认包含失效记录）。

    检索字段: content / subject / predicate / tags。
    排序: BM25 rank（FTS5 内置）；相同 rank 时按 importance_score 降序。

    ``workspace_ids`` 是可见集合（全局 + 当前工作区）；``None`` 表示不过滤，
    空集合表示什么都看不到。``include_inactive=False`` 时按契约 §3 只返回
    当前有效事实（自动召回走 ``search_semantic_scored``，那里默认即如此）。
    """
    clauses = ["memories_fts MATCH ?"]
    params: list[Any] = [query]
    if type is not None:
        clauses.append("m.type = ?")
        params.append(type.value)
    if workspace_id is not None:
        clauses.append("m.workspace_id = ?")
        params.append(workspace_id)
    condition, condition_params = _workspace_ids_condition("m.workspace_id", workspace_ids)
    if condition:
        clauses.append(condition)
        params.extend(condition_params)
    if not include_inactive:
        clauses.append(current_memory_sql("m"))
    where = " AND ".join(clauses)
    limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
    # Prefix all memories columns with m. to avoid ambiguity with memories_fts.content
    select_memory_columns_prefixed = ", ".join(
        f"m.{col.strip()}" for col in _SELECT_MEMORY_COLUMNS.split(",")
    )
    # ``CROSS JOIN`` 强制 FTS5 驱动（SQLite 里的 CROSS JOIN 会锁死连接顺序）：
    # 普通 JOIN 下，只要 ``m.workspace_id IN (...)`` 可用索引，SQLite 就会改成
    # 用 ``idx_memories_owner`` 驱动，对命中集里的每一行再全量扫一次 FTS5 虚表
    # —— 实测 5 万行 / 1 个工作区下 25ms → 4867ms。过滤必须发生在 FTS5 召回
    # 之后（FTS5 驱动 + 行级判定），而不是换驱动表。
    sql = (
        f"SELECT {select_memory_columns_prefixed} "
        f"FROM memories_fts CROSS JOIN memories m ON m.rowid = memories_fts.rowid "
        f"WHERE {where} "
        f"ORDER BY memories_fts.rank, m.importance_score DESC{limit_sql}"
    )
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        # FTS5 语法错误（query 含引号 / 连字符 / 未闭合短语等）不应让整条召回
        # 失败——查询语法类错误按预期输入降级为 LIKE 回退（安全审查 M-1）。
        #
        # 安全审查 M-1（2026-09-15）：原实现无条件吞掉**所有** OperationalError，
        # 会把「表缺失 / database is locked / disk I/O error / readonly / no such
        # column」这类**真实故障**也静默降级成全表 LIKE —— 正是 ``episodes.updated_at``
        # 列名错误得以长期隐藏的机制。现按消息特征区分：查询语法类属预期输入
        # （debug），其余类型升级为 warning（仍继续走 LIKE 回退，不改变召回契约）。
        # 注意 ``no such column`` **不**算语法类：它是 schema 缺陷，必须告警。
        #
        # 安全审查 M-2：不落 query 原文（PII at rest），只记长度。
        if _is_fts_syntax_error(exc):
            logger.debug(
                "FTS5 MATCH syntax error (query length {}): {}", len(query), exc
            )
        else:
            logger.warning(
                "FTS5 MATCH failed, falling back to LIKE (query length {}): {}",
                len(query),
                exc,
            )
        rows = []
    if rows:
        return [_row_to_memory(r) for r in rows]
    # 中文子串回退（RCA 2026-09-15 根因 5）：memories_fts 用
    # tokenize='unicode61'，连续 CJK 被切成一个整 token，因此「创作」永远匹配
    # 不到 content 里的「用户热爱创作，…」。无此回退时中文查询恒空。
    return _search_memories_like(
        conn,
        query,
        type=type,
        workspace_id=workspace_id,
        workspace_ids=workspace_ids,
        limit=limit,
        include_inactive=include_inactive,
    )


def _escape_like(value: str) -> str:
    """转义 LIKE 元字符（``%`` ``_`` ``\\``），避免 query 语义被通配符劫持。

    不转义时 ``search_memories(conn, "_")`` 会命中**整张表**（模式 ``%_%``
    等价于「任意非空串」），把子串回退退化成全表返回。反斜杠必须最先替换，
    否则会把后续插入的转义符二次转义。
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# FTS5 查询**语法**类错误的特征子串（小写匹配）。命中 → 视为预期输入（debug）；
# 未命中 → 视为库级故障（warning）。``no such column`` 刻意**不**在此列：它是
# schema 缺陷而非查询语法问题，必须告警（``episodes.updated_at`` 之鉴）。
_FTS_SYNTAX_MARKERS = (
    "fts5: syntax error",
    "unterminated string",
    "unknown special query",
    "phrase queries are not supported",
    "no such cursor",
)


def _is_fts_syntax_error(exc: sqlite3.OperationalError) -> bool:
    """区分「FTS5 查询语法问题」（预期输入）与「库级故障」（需告警）。"""
    message = str(exc).lower()
    return any(marker in message for marker in _FTS_SYNTAX_MARKERS)


def _search_memories_like(
    conn: sqlite3.Connection,
    query: str,
    *,
    type: MemoryType | None,
    workspace_id: str | None,
    workspace_ids: Sequence[str] | None = None,
    limit: int | None,
    include_inactive: bool = True,
) -> list[Memory]:
    """FTS5 零结果 / 语法错误时的 ``LIKE %query%`` 子串回退。

    为什么必需：``memories_fts`` 使用 ``tokenize='unicode61 remove_diacritics 2'``
    （``database.py`` §memories_fts），对连续 CJK 不做分词，整串是一个 token。
    因此任何**中文子串**查询（「创作」「记忆」）都命中不了 FTS5。
    排序为 ``ORDER BY importance_score DESC``。

    已知不完整（非回归，2026-09-15 审查记录）：调用方 ``search_memories`` 只在
    FTS **零命中**时才走这里，因此「query 是 A 行的整 token、同时又是 B 行 content
    的子串」时 B 行不会入选（删除无关的 A 行反而会让 B 行出现）。彻底修需要把
    FTS 与 LIKE 两段 SELECT 用 ``UNION`` 合并并定义去重/排序语义，属独立改动。

    本函数转义 LIKE 元字符（见 ``_escape_like``），且额外支持 ``type`` /
    ``workspace_id`` 过滤。
    """
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    fallback_terms = _fallback_search_terms([query])
    hit_exprs: list[str] = []
    like_params: list[str] = []
    for term in fallback_terms:
        hit_exprs.append("content LIKE ? ESCAPE '\\'")
        like_params.append(f"%{_escape_like(term)}%")
    if not hit_exprs:
        return []
    clauses = [f"({' OR '.join(hit_exprs)})"]
    params: list[Any] = [*like_params]
    if type is not None:
        clauses.append("type = ?")
        params.append(type.value)
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    condition, condition_params = _workspace_ids_condition("workspace_id", workspace_ids)
    if condition:
        clauses.append(condition)
        params.extend(condition_params)
    if not include_inactive:
        clauses.append(current_memory_sql("memories"))
    where = " AND ".join(clauses)
    limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
    hits_clause = " + ".join(
        f"CASE WHEN {expr} THEN 1 ELSE 0 END" for expr in hit_exprs
    )
    sql = (
        f"SELECT {flat}, ({hits_clause}) AS _hits FROM memories WHERE {where} "
        f"ORDER BY _hits DESC, importance_score DESC{limit_sql}"
    )
    rows = conn.execute(sql, [*like_params, *params]).fetchall()
    return [_row_to_memory(r) for r in rows]


# ---------- session_extraction_state ----------
# WU-A：idle 增量提取的 per-session 游标。表 schema 见 database.py
# ``session_extraction_state``；本节函数全部以 ``conn`` 为第一参数，与既有
# repository 约定一致（无 conn 即不写）。

_INSERT_EXTRACTION_STATE_SQL = """
    INSERT INTO session_extraction_state (
        session_key, last_count, last_source, last_extracted_at, updated_at
    ) VALUES (
        :session_key, :last_count, :last_source, :last_extracted_at, :updated_at
    )
    ON CONFLICT (session_key) DO UPDATE SET
        last_count = excluded.last_count,
        last_source = excluded.last_source,
        last_extracted_at = excluded.last_extracted_at,
        updated_at = excluded.updated_at
"""


def _row_to_extraction_state(row: sqlite3.Row) -> ExtractionState:
    return ExtractionState(
        session_key=row["session_key"],
        last_count=row["last_count"],
        last_source=row["last_source"],
        last_extracted_at=row["last_extracted_at"],
        updated_at=row["updated_at"],
        generation=row["generation"],
        last_seq=row["last_seq"],
    )


def get_extraction_state(
    conn: sqlite3.Connection,
    session_key: str,
) -> ExtractionState | None:
    """返回该 ``session_key`` 的最新提取游标；不存在返回 ``None``。"""
    row = conn.execute(
        "SELECT session_key, last_count, last_source, last_extracted_at, updated_at, "
        "generation, last_seq "
        "FROM session_extraction_state WHERE session_key = ?",
        (session_key,),
    ).fetchone()
    return _row_to_extraction_state(row) if row else None


def upsert_extraction_state(
    conn: sqlite3.Connection,
    session_key: str,
    last_count: int,
    source: str,
    extracted_at: str,
) -> None:
    """INSERT OR REPLACE（实际走 ON CONFLICT DO UPDATE）写入或更新游标。

    Args:
        session_key: 会话 key（PK）。
        last_count: 本次成功抽取覆盖到的 ``session.messages`` 长度。
        source: 本次抽取的来源标签（例如 ``idle`` / ``deletion``）。
        extracted_at: ISO-8601 UTC 时间戳（同时写 ``last_extracted_at`` 与
            ``updated_at``）。
    """
    conn.execute(
        _INSERT_EXTRACTION_STATE_SQL,
        {
            "session_key": session_key,
            "last_count": int(last_count),
            "last_source": source,
            "last_extracted_at": extracted_at,
            "updated_at": extracted_at,
        },
    )


def reset_extraction_state(conn: sqlite3.Connection, session_key: str) -> None:
    """删除该会话的游标行。无行被删除是合法状态，不报错。"""
    conn.execute(
        "DELETE FROM session_extraction_state WHERE session_key = ?",
        (session_key,),
    )


# ---------- generation-scoped last_seq（契约 §2.3） ----------
# 批次协议的进度指针：``(session_key, generation) -> last_seq``。表主键仍是
# ``session_key`` 单列，因此 generation 变化（fork / 清空后同名会话）在读取时
# 表现为「无进度」，而不是另开一行；旧 ``last_count`` 只作为迁移种子。


_UPDATE_EXTRACTION_SEQ_SQL = """
    INSERT INTO session_extraction_state (
        session_key, last_count, last_source, last_extracted_at, updated_at,
        generation, last_seq
    ) VALUES (
        :session_key, :last_count, :last_source, :last_extracted_at, :updated_at,
        :generation, :last_seq
    )
    ON CONFLICT (session_key) DO UPDATE SET
        last_count = excluded.last_count,
        last_source = excluded.last_source,
        last_extracted_at = excluded.last_extracted_at,
        updated_at = excluded.updated_at,
        generation = excluded.generation,
        last_seq = excluded.last_seq
"""


def get_extraction_seq(
    conn: sqlite3.Connection,
    session_key: str,
    generation: str,
) -> int:
    """返回该 ``(session_key, generation)`` 已提交到的 last_seq。

    - 行不存在 → ``0``（首次消费）。
    - 行的 generation 与请求一致 → 返回 ``last_seq``。
    - 行没有 generation（升级前写入的旧行）→ 用 ``last_count`` 作为迁移种子，
      避免旧会话升级后被整段重抽。
    - 行属于另一个 generation（fork / 清空）→ ``0``，新代从头消费。
    """
    row = conn.execute(
        "SELECT generation, last_seq, last_count "
        "FROM session_extraction_state WHERE session_key = ?",
        (session_key,),
    ).fetchone()
    if row is None:
        return 0
    stored_generation = str(row["generation"] or "")
    if stored_generation == generation:
        return int(row["last_seq"] or 0)
    if not stored_generation:
        return int(row["last_count"] or 0)
    return 0


def set_extraction_seq(
    conn: sqlite3.Connection,
    session_key: str,
    *,
    generation: str,
    last_seq: int,
    source: str,
    extracted_at: str,
    last_count: int | None = None,
) -> None:
    """写入 generation 内的进度；旧字段作为兼容镜像一并刷新。

    ``last_count`` 是旧游标的兼容镜像（只写不读），调用方传入本批覆盖到的
    消息条数；省略时沿用当前行值（缺失则 0）。
    """
    mirror_count = last_count
    if mirror_count is None:
        row = conn.execute(
            "SELECT last_count FROM session_extraction_state WHERE session_key = ?",
            (session_key,),
        ).fetchone()
        mirror_count = int(row["last_count"]) if row is not None else 0
    conn.execute(
        _UPDATE_EXTRACTION_SEQ_SQL,
        {
            "session_key": session_key,
            "last_count": int(mirror_count),
            "last_source": source,
            "last_extracted_at": extracted_at,
            "updated_at": extracted_at,
            "generation": generation,
            "last_seq": int(last_seq),
        },
    )


# ---------- T-12 retrieval adapters ----------
# 注：本段由 Phase 3 GROUP-D T-12 追加；既有代码完全未改。通道函数
# （channels/{semantic,episodes}.py）期望 store 提供：
#     search_semantic_scored(query, *, keywords, limit, workspace_ids, include_inactive)
#     search_episodes(entity=..., limit=..., workspace_ids=...)
#     list_recent_memories(*, since_days, limit, workspace_ids, include_inactive)
# （独立 recent 通道已删除，D09 2026-11-02；时间条件改由受限时间列表承担。）
# 真实实现在此；测试可用 stub 替代（见 tests/memory/retrieval/test_engine.py）。

from dataclasses import dataclass  # T-12: row dataclasses（追加于 T-12）  # noqa: E402


def _search_terms(query: str, keywords: list[str] | None) -> list[str]:
    """构造 FTS5/LIKE 逐词查询词表。

    terms = [query] + keywords（去重、去空、保留 query 首位）。
    query 恒在首位：即便关键词拆解质量差，原始查询仍有一条独立通路，
    保证「新机制不会让任何现有查询变差」。
    """
    seen: set[str] = set()
    result: list[str] = []
    for tok in [query] + (keywords or []):
        tok = tok.strip()
        if tok and tok not in seen:
            seen.add(tok)
            result.append(tok)
    return result


def _fallback_search_terms(terms: Sequence[str]) -> list[str]:
    """Expand CJK runs for the LIKE fallback only.

    FTS5's ``unicode61`` tokenizer treats an unbroken Chinese sentence as one
    token. The exact LIKE fallback therefore still misses a natural-language
    question whose wording differs from the stored memory. Keep the original
    terms first, then add conservative 4-character windows from each CJK run.
    The expansion is bounded and is never used for the primary FTS match, so
    ordinary English/identifier queries keep their existing behavior.
    """
    out: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        value = value.strip()
        if value and value not in seen and len(out) < _CJK_FALLBACK_MAX_TERMS:
            seen.add(value)
            out.append(value)

    for term in terms:
        _add(term)
        for piece in re.split(r"\s+", term):
            for run in _CJK_RUN_RE.findall(piece):
                if len(run) <= _CJK_FALLBACK_NGRAM:
                    # Preserve a whole standalone CJK term, but do not turn
                    # a short run inside punctuation/quotes into a broad LIKE.
                    if len(run) == _CJK_FALLBACK_NGRAM or piece.strip() == run:
                        _add(run)
                    continue
                for start in range(len(run) - _CJK_FALLBACK_NGRAM + 1):
                    _add(run[start:start + _CJK_FALLBACK_NGRAM])
                    if len(out) >= _CJK_FALLBACK_MAX_TERMS:
                        return out
    return out


_LEXICAL_TECHNICAL_TOKEN = (
    r"(?<![A-Za-z0-9_+#])(?:[A-Za-z]:[/\\]|\.{1,2}[/\\]|[/\\]{1,2})[A-Za-z0-9_]+"
    r"(?:[./\\-][A-Za-z0-9_]+)*[+#]*|"
    r"[A-Za-z0-9_]+(?:[./\\-][A-Za-z0-9_]+)+[+#]*|"
    r"[A-Za-z0-9_]+[+#]+|(?:\+|#|\.)[A-Za-z0-9_+]+"
)
_LEXICAL_TECHNICAL_RE = re.compile(_LEXICAL_TECHNICAL_TOKEN)
_LEXICAL_WORD_RE = re.compile(rf"{_LEXICAL_TECHNICAL_TOKEN}|[A-Za-z0-9_]+")
_LEXICAL_FILLER = frozenset({"什么", "怎么", "为什么", "之前", "当时", "请问", "这个", "那个", "我们", "如何"})


def _lexical_terms(query: str, keywords: list[str] | None) -> list[str]:
    """Keep the exact query first; add bounded CJK windows and identifier words."""
    result: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        value = value.strip()[:_LEXICAL_MAX_QUERY_CHARS]
        key = value.casefold()
        if value and key not in seen and len(result) < _CJK_FALLBACK_MAX_TERMS:
            seen.add(key)
            result.append(value)

    for value in _search_terms(query, keywords):
        if len(result) >= _CJK_FALLBACK_MAX_TERMS:
            break
        value = value[:_LEXICAL_MAX_QUERY_CHARS]
        add(value)
        for word in _LEXICAL_WORD_RE.findall(value):
            add(word)
        for run in _CJK_RUN_RE.findall(value):
            if run in _LEXICAL_FILLER:
                continue
            add(run)
            if len(run) > 3:
                for width in (3, 2):
                    for index in range(len(run) - width + 1):
                        piece = run[index:index + width]
                        if piece not in _LEXICAL_FILLER:
                            add(piece)
    return result


def _lexical_like_terms(terms: Sequence[str]) -> list[str]:
    """Keep leading ``%`` LIKE work bounded while sampling across the query.

    FTS still receives every bounded term. The leading-wildcard supplement is
    the expensive path, especially for natural-language CJK queries, so cap it
    and reserve slots for identifiers before sampling the remaining terms.
    """
    if len(terms) <= _LEXICAL_LIKE_MAX_TERMS:
        return list(terms)
    prioritized = [term for term in terms[1:] if _LEXICAL_TECHNICAL_RE.fullmatch(term)]
    selected = [terms[0], *prioritized[:_LEXICAL_LIKE_MAX_TERMS - 1]]
    slots = _LEXICAL_LIKE_MAX_TERMS - len(selected)
    if slots == 0:
        return selected
    remaining = [term for term in terms[1:] if term not in selected]
    if slots == 1:
        return [*selected, remaining[len(remaining) // 2]]
    return [
        *selected,
        *(remaining[round(index * (len(remaining) - 1) / (slots - 1))] for index in range(slots)),
    ]


def _lexical_key_terms(query: str) -> list[str]:
    """Whitespace-delimited keyword groups used for short-query precision."""
    pieces = [piece.strip(" \t\r\n？?！!。，,、：:；;") for piece in query.split()]
    return list(dict.fromkeys(piece for piece in pieces if piece))


def _lexical_datetime(value: str | datetime | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _lexical_recency(memory: Memory, now: datetime) -> float:
    confirmed = [stamp for stamp in (
        _lexical_datetime(memory.created_at), _lexical_datetime(memory.last_reviewed_at)
    ) if stamp is not None]
    if not confirmed:
        return 0.0
    days = max(0.0, (now - max(confirmed)).total_seconds() / 86400.0)
    return 0.06 / (1.0 + days / 30.0)


def _lexical_technical_pattern(term: str) -> str:
    literal = re.escape(term.casefold())
    if "/" in term or "\\" in term or "." in term[1:]:
        # A final period can end a sentence. An extension or child path
        # continues the path.
        suffix = r"[a-z0-9_+#/\\]|[.-]+[a-z0-9_]"
    else:
        suffix = r"[a-z0-9_+#]"
    # Keep the literal first so regex search can skip directly to its occurrences.
    return rf"{literal}(?<![a-z0-9_]{literal})(?!{suffix})"


def _lexical_field_match(field: str, term: str) -> bool:
    if not term:
        return False
    if _LEXICAL_TECHNICAL_RE.fullmatch(term):
        return re.search(_lexical_technical_pattern(term), field.casefold()) is not None
    if term.isascii() and len(term) <= 2:
        return re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_+#])",
            field, re.IGNORECASE,
        ) is not None
    return term.casefold() in field.casefold()


def search_lexical_recall(
    conn: sqlite3.Connection,
    query: str,
    *,
    keywords: list[str] | None = None,
    limit: int,
    workspace_ids: Sequence[str] | None = None,
    type: MemoryType | None = None,
    include_inactive: bool = False,
    now: str | datetime | None = None,
    candidate_window: int | None = None,
) -> list[tuple[Memory, float]]:
    """Bounded FTS5/LIKE union for keyword and smart recall; lower BM25 is better."""
    query = query.strip()[:_LEXICAL_MAX_QUERY_CHARS]
    if limit <= 0 or not query or workspace_ids is not None and not workspace_ids:
        return []
    terms = _lexical_terms(query, keywords)
    if not terms:
        return []
    technical_terms = _LEXICAL_TECHNICAL_RE.findall(query)
    path_terms = [term for term in technical_terms if "/" in term or "\\" in term]
    technical_pattern = (
        re.compile("|".join(map(_lexical_technical_pattern, path_terms or technical_terms)))
        if technical_terms else None
    )
    window = candidate_window if candidate_window is not None else max(20, min(3 * limit, 150))
    flat = ", ".join(f"m.{column.strip()}" for column in _SELECT_MEMORY_COLUMNS.split(","))
    scope, scope_params = _workspace_ids_condition("m.workspace_id", workspace_ids)
    weights = ", ".join(str(float(weight)) for weight in _LEXICAL_BM25_WEIGHTS)
    filters = ["memories_fts MATCH ?", f"memories_fts.rank MATCH 'bm25({weights})'"]
    if scope:
        filters.append(scope)
    if type is not None:
        filters.append("m.type = ?")
        scope_params.append(type.value)
    if not include_inactive:
        filters.append(current_memory_sql("m"))
    fts_terms = [term for term in terms if re.search(r"\w", term)]
    matches: dict[str, tuple[Memory, float | None]] = {}
    if fts_terms:
        # FTS phrases are quoted individually; doubling quotes neutralizes MATCH syntax.
        expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in fts_terms)
        sql = (
            f"SELECT {flat}, memories_fts.rank AS _rank "
            "FROM memories_fts CROSS JOIN memories m ON m.rowid = memories_fts.rowid "
            f"WHERE {' AND '.join(filters)} ORDER BY memories_fts.rank LIMIT ?"
        )
        try:
            for row in conn.execute(sql, [expression, *scope_params, window]):
                memory = _row_to_memory(row)
                matches[memory.id] = (memory, float(row["_rank"]))
        except sqlite3.OperationalError as exc:
            if not _is_fts_syntax_error(exc):
                logger.warning("FTS5 MATCH failed in lexical recall: {}", exc)

    # LIKE supplements FTS even when FTS found records; unicode61 does not split CJK runs.
    columns = ("content", "subject", "predicate", "tags")
    like_terms = _lexical_like_terms(terms)
    clauses = [
        f"{column} LIKE ? ESCAPE '\\'"
        for _term in like_terms
        for column in columns
    ]
    patterns = [f"%{_escape_like(term)}%" for term in like_terms for _ in columns]
    like_scope, like_scope_params = _workspace_ids_condition("workspace_id", workspace_ids)
    like_filters = [f"({' OR '.join(clauses)})"]
    if like_scope:
        like_filters.append(like_scope)
    if type is not None:
        like_filters.append("type = ?")
        like_scope_params.append(type.value)
    if not include_inactive:
        like_filters.append(current_memory_sql("memories"))
    # The exact phrase is promoted before the bounded window is taken.
    exact_patterns = [f"%{_escape_like(query)}%" for _ in columns]
    priority = " + ".join(f"CASE WHEN {column} LIKE ? ESCAPE '\\' THEN 1 ELSE 0 END" for column in columns)
    order = f"({priority}) DESC, rowid"
    if technical_pattern is not None:
        # Promote boundary-checked hits in the existing LIKE candidate window.
        pattern = technical_pattern

        def exact_technical_match(*fields: str) -> bool:
            return any(pattern.search(field.casefold()) for field in fields)

        conn.create_function("memory_exact_technical_match", len(columns), exact_technical_match)
        order = f"memory_exact_technical_match({', '.join(columns)}) DESC, {order}"
    like_sql = (
        f"SELECT {' '.join(_SELECT_MEMORY_COLUMNS.split())} FROM memories "
        f"WHERE {' AND '.join(like_filters)} ORDER BY {order} LIMIT ?"
    )
    for row in conn.execute(like_sql, [*patterns, *like_scope_params, *exact_patterns, window]):
        memory = _row_to_memory(row)
        matches.setdefault(memory.id, (memory, None))

    clock = _lexical_datetime(now) or datetime.now(timezone.utc)
    effective = [term for term in terms[1:] if term.casefold() not in _LEXICAL_FILLER]
    threshold = max(2, math.ceil(len(effective) * 0.15)) if len(effective) >= 4 else 1
    key_terms = _lexical_key_terms(query)
    keyword_group = len(key_terms) >= 2 and all(_CJK_RUN_RE.fullmatch(term) for term in key_terms)
    ranked: list[tuple[tuple[bool, int, int, int, float, str], Memory]] = []
    for memory, raw in matches.values():
        fields = (memory.subject, memory.predicate, " ".join(memory.tags), memory.content)
        technical_match = technical_pattern is not None and any(
            technical_pattern.search(field.casefold()) for field in fields
        )
        if path_terms and not technical_match:
            continue
        full = max(
            (priority for field, priority in zip(fields, (3, 3, 2, 1), strict=True)
             if _lexical_field_match(field, query)),
            default=0,
        )
        coverage = sum(any(_lexical_field_match(field, term) for field in fields)
                       for term in effective)
        if keyword_group and not full:
            # Overlapping fragments of one term cannot supply evidence for another.
            matched_keys = [term for term in key_terms
                            if any(_lexical_field_match(field, term) for field in fields)]
            if len(matched_keys) < 2:
                continue
        if full == 0 and coverage < threshold and not technical_match:
            continue
        adjusted = raw * (1.0 + _lexical_recency(memory, clock)) if raw is not None else 0.0
        ranked.append(
            (
                (not technical_match, -full, -coverage, 0 if raw is not None else 1, adjusted, memory.id),
                memory,
            )
        )
    ranked.sort(key=lambda item: item[0])
    selected = ranked[:limit]
    count = len(selected)
    return [(memory, (count - index) / count) for index, (_, memory) in enumerate(selected)]


def search_semantic_scored(
    conn: sqlite3.Connection,
    query: str,
    *,
    keywords: list[str] | None = None,
    limit: int = 30,
    workspace_ids: Sequence[str] | None = None,
    type: MemoryType | None = None,
    include_inactive: bool = False,
) -> list[tuple[Memory, float]]:
    """语义召回：FTS5 真实 ``bm25()`` 分（页内归一化）。

    有效性过滤（契约 §3）：默认只返回当前有效事实（未过期、未被替代），与向量
    回表的 ``get_current_memory`` 使用同一个 ``current_memory_sql`` 谓词；管理
    查询显式传 ``include_inactive=True`` 才放开。

    修正记录（2026-09-16）：原实现用 ``_pseudo_bm25_score(float(idx))``，即
    **枚举序号**而非 bm25 —— 首名恒 1.0、次名恒 0.5、第三名 0.333，形成阶梯。
    这在纯 FTS5 场景无害，但向量并集（spec §4.6 的 ``max()`` 融合）会因此
    让 FTS5 首名永远压过向量分（bge 中文短句实测 0.5~0.9），表现为「向量接上了
    但排序毫无变化」。

    归一化刻意用**页内 min-max** 而非 ``1/(1+rank)`` 一类绝对值压缩：FTS5 的
    ``bm25()`` 取值是负的且无界（更相关 = 更负），min-max 只依赖**次序**，
    对符号约定免疫，且保证首名 = 1.0、末名 = 0.0，与向量的 [0,1] 同量纲。
    """
    # 构造逐词查询词表
    terms = _search_terms(query, keywords)

    # FTS5 逐词 OR 短语查询：每个 term 用双引号包裹以中性化特殊字符
    match_expr = " OR ".join(f'"{t}"' for t in terms)

    flat = ", ".join(f"m.{c.strip()}" for c in _SELECT_MEMORY_COLUMNS.split(","))
    condition, condition_params = _workspace_ids_condition("m.workspace_id", workspace_ids)
    where = "memories_fts MATCH ?"
    if condition:
        where = f"{where} AND {condition}"
    if type is not None:
        where = f"{where} AND m.type = ?"
        condition_params.append(type.value)
    if not include_inactive:
        where = f"{where} AND {current_memory_sql('m')}"
    # 同 ``search_memories``：``CROSS JOIN`` 强制 FTS5 驱动，避免工作区过滤
    # 把计划换成「索引驱动 + 逐行全扫 FTS5」而放大千倍延迟。
    sql = (
        f"SELECT {flat}, bm25(memories_fts) AS _rank "
        f"FROM memories_fts CROSS JOIN memories m ON m.rowid = memories_fts.rowid "
        f"WHERE {where} "
        f"ORDER BY _rank LIMIT ?"
    )
    try:
        rows = conn.execute(sql, [match_expr, *condition_params, int(limit)]).fetchall()
    except sqlite3.OperationalError as exc:
        if _is_fts_syntax_error(exc):
            logger.debug("FTS5 MATCH syntax error in semantic scored: {}", exc)
        else:
            logger.warning("FTS5 MATCH failed in semantic scored: {}", exc)
        rows = []

    if rows:
        ranks = [float(r["_rank"]) for r in rows]
        lo, hi = min(ranks), max(ranks)
        span = hi - lo
        out: list[tuple[Memory, float]] = []
        for row, rank in zip(rows, ranks, strict=True):
            # rank 越小越相关（FTS5 惯例），故 (hi - rank) / span 使首名 = 1.0
            score = 1.0 if span <= 0.0 else (hi - rank) / span
            out.append((_row_to_memory(row), score))
        return out

    # 逐词 LIKE：每词单独 LIKE content，再按命中词数 + importance_score 排序
    # terms 至少含 query，故恒有至少一个 LIKE 条件
    fallback_terms = _fallback_search_terms(terms)
    hit_exprs: list[str] = []
    like_params: list[str] = []
    for tok in fallback_terms:
        escaped = _escape_like(tok)
        like_params.append(f"%{escaped}%")
        hit_exprs.append("content LIKE ? ESCAPE '\\'")
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    _hits_clause = " + ".join(f"CASE WHEN {e} THEN 1 ELSE 0 END" for e in hit_exprs)
    like_where = f"({' OR '.join(hit_exprs)})"
    like_condition, like_condition_params = _workspace_ids_condition(
        "workspace_id", workspace_ids
    )
    if like_condition:
        like_where = f"{like_where} AND {like_condition}"
    if type is not None:
        like_where = f"{like_where} AND type = ?"
        like_condition_params.append(type.value)
    if not include_inactive:
        like_where = f"{like_where} AND {current_memory_sql('memories')}"
    sql = (
        f"SELECT {flat}, ({_hits_clause}) AS _hits "
        f"FROM memories WHERE {like_where} "
        f"ORDER BY _hits DESC, importance_score DESC LIMIT {int(limit)}"
    )
    rows = conn.execute(
        sql, [*like_params, *like_params, *like_condition_params]
    ).fetchall()
    return [(_row_to_memory(r), _pseudo_bm25_score(float(idx))) for idx, r in enumerate(rows)]


def count_semantic_matches_unfiltered(
    conn: sqlite3.Connection,
    query: str,
    *,
    keywords: list[str] | None = None,
) -> dict[str, int]:
    """统计文本命中数（**忽略工作区可见性条件**）。

    用途：区分「检索 0 条」是**词没匹配上**，还是**匹配上了但被工作区隔离挡掉**
    ——后者在可见集合过滤下根本不进命中列表，只看结果日志无法分辨。

    只在可见集合内结果为空时调用（诊断用途），常态热路径不付这份开销。
    计数有上限（``_MATCH_COUNT_CAP``）：诊断只关心「有没有匹配上」，
    不需要精确总数，封顶避免宽泛词触发全表扫描。
    """
    terms = _search_terms(query, keywords)
    match_expr = " OR ".join(f'"{t}"' for t in terms)

    fts5_count = 0
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM ("
            "SELECT 1 FROM memories_fts WHERE memories_fts MATCH ? LIMIT ?"
            ")",
            [match_expr, _MATCH_COUNT_CAP],
        ).fetchone()
        fts5_count = int(row[0]) if row else 0
    except sqlite3.OperationalError as exc:
        logger.debug("FTS5 MATCH syntax error in match count: {}", exc)

    like_count = 0
    hit_exprs: list[str] = []
    like_params: list[str] = []
    for tok in terms:
        escaped = _escape_like(tok)
        like_params.append(f"%{escaped}%")
        hit_exprs.append("content LIKE ? ESCAPE '\\'")
    if hit_exprs:
        like_where = f"({' OR '.join(hit_exprs)})"
        try:
            row = conn.execute(
                f"SELECT COUNT(*) FROM (SELECT 1 FROM memories WHERE {like_where} LIMIT ?)",
                [*like_params, _MATCH_COUNT_CAP],
            ).fetchone()
            like_count = int(row[0]) if row else 0
        except sqlite3.OperationalError as exc:
            logger.debug("LIKE match count failed: {}", exc)

    return {"fts5": fts5_count, "like": like_count}


def search_episodes(
    conn: sqlite3.Connection,
    *,
    entity: str,
    limit: int = 5,
    workspace_ids: Sequence[str] | None = None,
) -> list["_EpisodeRow"]:
    """按检索词 LIKE 子串匹配 episodes 的**可检索投影**。

    投影 = ``summary`` + ``goal`` + ``entities`` + ``tools_used``：这四列是情节
    对查询暴露的确定性文本面；``session_id`` 一并保留，供按会话定位。``action_nodes``
    刻意不在投影内——它是按需证据，整包进检索面既放大载荷也带来大量误命中
    （spec §6.1）。真实 FTS5 关联仍属未来增强，本函数保持 LIKE 兜底。

    列名修正（2026-09-15，与 RCA 根因 1 同族）：原实现选 ``updated_at``，但
    ``episodes`` 表自 schema v1 起就没有该列（只有 ``started_at`` / ``ended_at``），
    因此**每次调用**都抛 ``no such column: updated_at``。之所以从未暴露：episodes
    通道仅在 query 含路径/扩展名实体时才走到这里（``channels/episodes.py``），
    普通 query 直接返回 ``[]``，计数器显示的「OK n=0」从未真正执行 SQL。
    改用 ``ended_at`` 作为时间戳。

    检索面扩容（2026-11-02）：此前只比 ``summary`` / ``session_id`` 两列，而 LLM
    写的技术词标签只落在 ``entities``、中文意图在 ``goal``、工具名在 ``tools_used``
    ——三列都存了却完全不参与检索（实测 ``entity="storage.py"`` 在一条 entities
    命中的 episode 上 0 命中）。LIKE 的通配符只有 ``%`` 与 ``_``，``_escape_like``
    已统一转义。

    排序（2026-11-02）：此前无 ``ORDER BY``，SQLite 按 rowid（插入序）返回 →
    命中多条时 ``LIMIT`` 只拿到**最老**的几条，表现为「明明有记录却召不回」。
    同一通道内命中都是子串匹配、相关度相同，故按发生时间倒序；``ended_at`` 用
    ``datetime()`` 归一后再比（兼容 ``'T'`` 与空格两种历史格式），``id`` 兜底
    把次序补成全序，时间戳相同也稳定，不依赖插入顺序。

    安全审查 M-4（2026-09-15）：本函数同样要转义 LIKE 元字符。``entity`` 由
    ``channels/episodes.py`` 的确定性投影产出，``_`` 属 ``\\w`` 可通过，未转义时
    entity ``a_c.py`` 会命中 ``abc.py`` / ``aXc.py``（过召回，非注入）。
    """
    pattern = f"%{_escape_like(entity)}%"
    # OR 分支必须先加括号：否则追加的 AND 条件会被 OR 吃掉（可见性过滤失效）。
    where = (
        "(summary LIKE ? ESCAPE '\\' OR goal LIKE ? ESCAPE '\\' "
        "OR entities LIKE ? ESCAPE '\\' OR tools_used LIKE ? ESCAPE '\\' "
        "OR session_id LIKE ? ESCAPE '\\')"
    )
    condition, condition_params = _workspace_ids_condition("workspace_id", workspace_ids)
    if condition:
        where = f"{where} AND {condition}"
    cur = conn.execute(
        f"SELECT id, summary, session_id, workspace_id, ended_at "
        f"FROM episodes WHERE {where} "
        f"ORDER BY datetime(ended_at) DESC, id DESC LIMIT ?",
        [pattern] * 5 + [*condition_params, limit],
    )
    return [
        _EpisodeRow(
            id=row[0],
            summary=row[1],
            session_id=row[2],
            workspace_id=row[3],
            ended_at=row[4],
        )
        for row in cur.fetchall()
    ]


def list_recent_memories(
    conn: sqlite3.Connection,
    *,
    since_days: int,
    limit: int,
    workspace_ids: Sequence[str] | None = None,
    include_inactive: bool = False,
) -> list[Memory]:
    """受限时间列表：窗口内**当前有效**事实，按保存（更新）时间倒序。

    只服务于「最近保存的记忆」这类**明确纯时间查询**——时间浏览，不冒充相关性
    匹配。普通查询的时间偏好由 ``reranker`` 的时效次级排序承担，本函数不参与
    自动召回。

    时间比较**不能**直接比 TEXT：生产写入点（``extractor.py``、
    ``webui/memory_api.py``、``update_memory``）都走 ``isoformat()``，即 ``'T'``
    分隔；把 ``datetime`` 对象直接绑进 SQLite 时落库为**空格分隔**格式。两种
    格式混存时字符串比较会失准（``' '(0x20) < 'T'(0x54)``）→ 用 ``datetime()``
    把两侧归一后再比，对两种格式与 ``+00:00`` 偏移都成立。
    """
    clauses = ["datetime(updated_at) >= datetime('now', ?)"]
    params: list[Any] = [f"-{int(since_days)} days"]
    condition, condition_params = _workspace_ids_condition("workspace_id", workspace_ids)
    if condition:
        clauses.append(condition)
        params.extend(condition_params)
    if not include_inactive:
        clauses.append(current_memory_sql("memories"))
    params.append(int(limit))
    flat = " ".join(_SELECT_MEMORY_COLUMNS.split())
    rows = conn.execute(
        f"SELECT {flat} FROM memories "
        f"WHERE {' AND '.join(clauses)} "
        f"ORDER BY datetime(updated_at) DESC LIMIT ?",
        params,
    ).fetchall()
    return [_row_to_memory(row) for row in rows]


def _pseudo_bm25_score(rank: float) -> float:
    """``bm25_rank_to_score`` 内联版：避免在既有文件中新增顶层 import。"""
    return 1.0 / (1.0 + max(0.0, rank))


def known_workspace_ids(conn: sqlite3.Connection) -> set[str]:
    """库中已出现的工作区键（memories + episodes）。

    面板手动新增/改归属时用它校验目标工作区是否已登记。表缺失（未初始化 schema
    的库）时跳过该表，不抛异常。
    """
    ids: set[str] = set()
    for table in ("memories", "episodes"):
        try:
            rows = conn.execute(f"SELECT DISTINCT workspace_id FROM {table}").fetchall()
        except sqlite3.OperationalError:
            continue
        ids.update(str(row[0]) for row in rows if row[0])
    return ids


@dataclass
class _EpisodeRow:
    """``search_episodes`` 返回的轻量 row：与 ``channels/episodes`` 期望属性对齐。"""

    id: str
    summary: str
    session_id: str
    workspace_id: str
    ended_at: str


# ---------- vector_sync_state ----------
# Q2 选新表（database.py § vector_sync_state）。单行表，id 恒为 1。


@dataclass
class VectorSyncState:
    """``vector_sync_state`` 单行表映射。"""

    cursor: str
    indexed: int
    deleted: int
    last_error: str
    updated_at: str


def get_vector_sync_state(conn: sqlite3.Connection) -> VectorSyncState | None:
    """读取同步游标；表空返回 ``None``。"""
    row = conn.execute(
        "SELECT cursor, indexed, deleted, last_error, updated_at "
        "FROM vector_sync_state WHERE id = 1"
    ).fetchone()
    if row is None:
        return None
    return VectorSyncState(
        cursor=row["cursor"],
        indexed=row["indexed"],
        deleted=row["deleted"],
        last_error=row["last_error"],
        updated_at=row["updated_at"],
    )


def upsert_vector_sync_state(
    conn: sqlite3.Connection,
    *,
    cursor: str,
    indexed: int,
    deleted: int,
    last_error: str,
) -> None:
    """写入单行同步游标（id 恒为 1）。"""
    conn.execute(
        "INSERT INTO vector_sync_state (id, cursor, indexed, deleted, last_error, updated_at) "
        "VALUES (1, :cursor, :indexed, :deleted, :last_error, :updated_at) "
        "ON CONFLICT (id) DO UPDATE SET "
        "cursor = excluded.cursor, indexed = excluded.indexed, "
        "deleted = excluded.deleted, last_error = excluded.last_error, "
        "updated_at = excluded.updated_at",
        {
            "cursor": cursor,
            "indexed": int(indexed),
            "deleted": int(deleted),
            "last_error": last_error,
            "updated_at": _now_iso(),
        },
    )


# ---------- runtime_memory ----------

_RUNTIME_MEMORY_COLUMNS = (
    'id, target, content, importance, workspace_id, branches, created_at, updated_at'
)


def _row_to_runtime_memory(row: sqlite3.Row) -> RuntimeMemoryEntry:
    return RuntimeMemoryEntry(
        id=row['id'],
        target=RuntimeMemoryTarget(row['target']),
        content=row['content'],
        workspace_id=row['workspace_id'],
        importance=RuntimeMemoryImportance(row['importance']),
        branches=list(json.loads(row['branches'] or '[]')),
        created_at=row['created_at'],
        updated_at=row['updated_at'],
    )


def add_runtime_memory(conn: sqlite3.Connection, entry: RuntimeMemoryEntry) -> None:
    """插入一条运行时记忆；重复内容由唯一索引在库层拒绝。"""
    conn.execute(
        f"INSERT INTO runtime_memory ({_RUNTIME_MEMORY_COLUMNS}) "
        "VALUES (:id, :target, :content, :importance, :workspace_id, :branches, "
        ":created_at, :updated_at)",
        entry.to_row(),
    )


def list_runtime_memory(
    conn: sqlite3.Connection, *, target: str, workspace_ids: Sequence[str]
) -> list[RuntimeMemoryEntry]:
    """按 target 与可见工作区键列出条目（空集合直接返回空，不查库）。"""
    ids = list(workspace_ids)
    if not ids:
        return []
    placeholders = ','.join('?' for _ in ids)
    rows = conn.execute(
        f"SELECT {_RUNTIME_MEMORY_COLUMNS} FROM runtime_memory "
        f"WHERE target = ? AND workspace_id IN ({placeholders}) "
        "ORDER BY created_at ASC, id ASC",
        [target, *ids],
    ).fetchall()
    return [_row_to_runtime_memory(row) for row in rows]


def update_runtime_memory(conn: sqlite3.Connection, entry: RuntimeMemoryEntry) -> None:
    conn.execute(
        "UPDATE runtime_memory SET content = :content, importance = :importance, "
        "workspace_id = :workspace_id, branches = :branches, updated_at = :updated_at "
        "WHERE id = :id",
        entry.to_row(),
    )


def delete_runtime_memory(conn: sqlite3.Connection, memory_id: str) -> None:
    conn.execute("DELETE FROM runtime_memory WHERE id = ?", (memory_id,))
