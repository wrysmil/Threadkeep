"""store 适配层：把 ``MemoryDatabase`` 适配成召回通道期望的 store 契约。

背景（RCA 2026-09-15 根因 1）：``RetrievalEngine`` 原先直接持有
``MemoryDatabase``，而各通道以**方法**形式调用 store
（``store.search_semantic_scored(...)`` 等）；真实实现却是
``threadkeep.memory.repository`` 的**模块级函数**（首参 ``conn``）。
两者对不上 → 每次召回都抛 ``AttributeError`` → ``candidates`` 恒空 →
``retrieve_with_ids`` 恒返回 ``("", [])``。而该异常在 ``engine.py`` 里被
静默 ``continue`` 吞掉，所以故障多年不可见。

本模块是二者之间**唯一**的适配点：对外暴露通道期望的方法，对内按调用
粒度开关 ``MemoryDatabase.connect()``，复用 repository 的既有 SQL。

语义方法（``search_semantic_scored``）做**FTS5/LIKE ∪ 向量名次 RRF 融合**
（spec §6.1）：传入 ``vector_store`` 时两路使用同一候选窗口，按名次融合；
不传时行为与纯文本路径一致。

有效性语义只有一处（契约 §3）：SQL 候选由 ``repository.current_memory_sql``
过滤，向量独有 id 回表由 ``repository.get_current_memory`` 用同一谓词判定——
本模块不再自带 ``_is_live`` / ``_is_visible`` 第二套判定。

注（D09 2026-11-02）：独立 recent 通道已删除；「最近」改由 ``engine`` 的显式
时间浏览（``list_recent_memories``）与 ``reranker`` 的时效次级排序承担。
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from loguru import logger

from threadkeep.memory import repository
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import MemoryType
from threadkeep.memory.retrieval import trace
from threadkeep.memory.retrieval.candidate import MemoryHit
from threadkeep.memory.retrieval.reranker import rrf_scores
from threadkeep.memory.vector.store import VectorStore

_RRF_K = 60
# 两路皆第 1 名的理论上界 ≈ 0.032787：用于把融合分归一化到 (0, 1]
_RRF_MAX = 2.0 / (_RRF_K + 1)
_MIN_VECTOR_SCORE = 0.60
_QUESTION_MIN_VECTOR_SCORE = 0.40
_CJK_CHARACTER = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_CJK_KEYWORD = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}")


def _vector_score_floor(query: str) -> float:
    """Allow paraphrases of full questions at lower similarity than short terms."""
    cjk_count = len(_CJK_CHARACTER.findall(query))
    words = query.split()
    if (
        len(words) >= 6
        or (len(words) == 1 and cjk_count >= 12)
        or (cjk_count >= 5 and any(char in query for char in "？?！!。，、"))
    ):
        return _QUESTION_MIN_VECTOR_SCORE
    return _MIN_VECTOR_SCORE


class MemoryStoreAdapter:
    """把 ``MemoryDatabase`` 适配为检索通道期望的 store 契约。

    方法契约（与 ``threadkeep/memory/retrieval/channels/*.py`` 调用点对应）：

    - ``search_semantic_scored(query, *, keywords, limit, workspace_ids,
      include_inactive) -> list[(Memory, float)]``
    - ``search_episodes(*, entity, limit, workspace_ids) -> list[_EpisodeRow]``
    - ``list_recent_memories(*, since_days, limit, workspace_ids,
      include_inactive) -> list[Memory]``

    测试替身见 ``tests/memory/retrieval/test_engine.py::_StubStore``——
    本类与它实现同一方法集。
    """

    def __init__(
        self,
        database: MemoryDatabase,
        *,
        vector_store: Any = None,
        clock: Any = None,
    ) -> None:
        self._database = database
        self._vector_store = vector_store
        self._clock = clock

    def _now(self) -> datetime:
        """当前时间；注入 clock 时使用虚拟墙上时间。"""
        if self._clock is not None:
            return self._clock.wall_now()
        return datetime.now(timezone.utc)

    def record_accesses(self, hits: Sequence[MemoryHit]) -> None:
        """记录实际输出的条目；分表、限定工作区，不级联情节关联的事实。

        这是访问遥测，不参与检索评分。自增在 SQL 内完成，保留内容更新时间。
        """
        unique = {hit.key: hit for hit in hits}
        if not unique:
            return
        now = self._now().isoformat()
        with self._database.connect() as conn:
            for hit in unique.values():
                if hit.kind == "memory":
                    conn.execute(
                        "UPDATE memories SET access_count = access_count + 1, "
                        "last_accessed_at = ? WHERE id = ? AND workspace_id = ?",
                        (now, hit.record_id, hit.workspace_id),
                    )
                elif hit.kind == "episode":
                    conn.execute(
                        "UPDATE episodes SET access_count = access_count + 1 "
                        "WHERE id = ? AND workspace_id = ?",
                        (hit.record_id, hit.workspace_id),
                    )

    # ----- 语义通道 -----
    def search_semantic_scored(
        self,
        query: str,
        *,
        keywords: list[str] | None = None,
        limit: int = 30,
        workspace_ids: Sequence[str] | None = None,
        memory_type: MemoryType | None = None,
        include_inactive: bool = False,
    ) -> list[tuple[Any, float]]:
        """语义召回：FTS5/LIKE ∪ 向量，按 RRF 名次融合（spec §6.1）。

        词法按 BM25、匹配覆盖和新鲜度排序。向量先按余弦门槛和 SQLite
        权威记录筛选。RRF 使用两路的名次，双路首位的 relevance 为 1.0。

        有效性（契约 §3）：默认只看当前有效事实；``include_inactive=True``
        供管理查询放开。向量独有 id 回表复用同一 SQL 谓词。
        """
        if limit <= 0:
            return []
        window = max(20, min(3 * limit, 150))
        with self._database.connect() as conn:
            fts5_started = time.perf_counter()
            fts5_hits = repository.search_lexical_recall(
                conn,
                query,
                keywords=keywords,
                limit=window,
                workspace_ids=workspace_ids,
                type=memory_type,
                include_inactive=include_inactive,
                now=self._now(),
                candidate_window=window,
            )
            fts5_ms = (time.perf_counter() - fts5_started) * 1000

        # 向量路：故障时静默降级为纯文本（D4）。
        vector_hits: list[tuple[Any, float]] = []
        vector_rows: dict[str, Any] = {}
        discarded_inactive: list[str] = []
        discarded_invisible: list[str] = []
        if self._vector_store is not None:
            try:
                if isinstance(self._vector_store, VectorStore):
                    raw_hits = self._vector_store.search(
                        query, limit=window, workspace_ids=workspace_ids,
                        memory_type=memory_type, overfetch=window,
                    )
                else:
                    raw_hits = self._vector_store.search(query, limit=window)[:window]
                min_score = _vector_score_floor(query)
                keywords_in_query = query.split()
                compound_keywords = (
                    min_score == _MIN_VECTOR_SCORE
                    and len(keywords_in_query) >= 2
                    and all(_CJK_KEYWORD.fullmatch(term) for term in keywords_in_query)
                )
                candidate_floor = _QUESTION_MIN_VECTOR_SCORE if compound_keywords else min_score
                seen: set[str] = set()
                with self._database.connect() as conn:
                    candidates: list[tuple[str, float]] = []
                    for raw_id, score in raw_hits:
                        mid = str(raw_id)
                        if mid in seen or not math.isfinite(score) or score < candidate_floor:
                            continue
                        seen.add(mid)
                        candidates.append((mid, score))
                    rows = repository.get_current_memories(
                        conn,
                        [mid for mid, _score in candidates],
                        workspace_ids=workspace_ids,
                        type=memory_type,
                        include_inactive=include_inactive,
                    )
                    rows_by_id = {mem.id: mem for mem in rows}
                    probe_rows: dict[str, Any] = {}
                    missing = [mid for mid, _score in candidates if mid not in rows_by_id]
                    if missing:
                        probe_rows = {
                            mem.id: mem
                            for mem in repository.get_current_memories(
                                conn,
                                missing,
                                workspace_ids=None,
                                type=memory_type,
                                include_inactive=include_inactive,
                            )
                        }
                    for mid, score in candidates:
                        mem = rows_by_id.get(mid)
                        if mem is None:
                            visible_probe = probe_rows.get(mid)
                            (discarded_invisible if visible_probe else discarded_inactive).append(mid)
                            continue
                        if score < min_score and not any(
                            keyword in field
                            for keyword in keywords_in_query
                            for field in (mem.subject, mem.predicate, *mem.tags)
                        ):
                            continue
                        vector_rows[mid] = mem
                        vector_hits.append((mid, score))
                        if len(vector_hits) == window:
                            break
            except Exception as exc:  # noqa: BLE001 - 向量故障绝不上抛
                logger.warning("vector channel failed, degrading to fts5: {}", exc)
                vector_hits = []
                vector_rows = {}

        fts5_by_id = {mem.id: mem for mem, _s in fts5_hits}
        rrf = rrf_scores(
            [
                list(fts5_by_id),
                [mid for mid, _score in vector_hits],
            ],
            k=_RRF_K,
        )
        ordered = sorted(rrf.items(), key=lambda kv: (-kv[1], kv[0]))

        out: list[tuple[Any, float]] = []
        content_by_id = {mem.id: mem.content for mem, _ in fts5_hits}
        content_by_id.update({mid: mem.content for mid, mem in vector_rows.items()})
        for mid, rrf_score in ordered[:limit]:
            mem = fts5_by_id.get(mid) or vector_rows[mid]
            out.append((mem, min(1.0, rrf_score / _RRF_MAX)))

        # 诊断：可见集合内一条都没有时，回答「是没匹配上还是被工作区挡掉」。
        # 文本侧的工作区过滤是 SQL 预过滤，被挡的行不进命中列表 → 只看结果
        # 分辨不出来，故补一次**忽略可见性**的计数（仅此空结果路径付开销）。
        unfiltered_matches: dict[str, int] | None = None
        if not out and workspace_ids is not None:
            with self._database.connect() as conn:
                unfiltered_matches = repository.count_semantic_matches_unfiltered(
                    conn, query, keywords=keywords
                )

        trace.hybrid(
            query=query,
            fts5_hits=fts5_hits,
            vector_hits=vector_hits,
            merged=rrf,
            out=out,
            content_by_id=content_by_id,
            discarded_inactive=discarded_inactive,
            discarded_invisible=discarded_invisible,
            unfiltered_matches=unfiltered_matches,
            limit=limit,
        )
        trace.elapsed(stage="语义路 FTS5 查询", ms=fts5_ms)
        return out

    # ----- 情节通道 -----
    def search_episodes(
        self, *, entity: str, limit: int = 5, workspace_ids: Sequence[str] | None = None
    ) -> list[Any]:
        """按实体名召回 episode。"""
        with self._database.connect() as conn:
            return repository.search_episodes(
                conn, entity=entity, limit=limit, workspace_ids=workspace_ids
            )

    # ----- 显式时间浏览（不是召回通道）-----
    def list_recent_memories(
        self,
        *,
        since_days: int,
        limit: int,
        workspace_ids: Sequence[str] | None = None,
        include_inactive: bool = False,
    ) -> list[Any]:
        """受限时间列表：窗口内当前有效事实，按保存时间倒序。"""
        with self._database.connect() as conn:
            return repository.list_recent_memories(
                conn,
                since_days=since_days,
                limit=limit,
                workspace_ids=workspace_ids,
                include_inactive=include_inactive,
            )
