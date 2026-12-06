"""P2 每日盘账：衰减、归档、规则级去重、checkpoint 续跑与预算裁剪。"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from threadkeep.memory import decay
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.lifecycle import MEMORY_MD_MAX_CHARS, MemoryLifecycle
from threadkeep.memory.models import Memory, MemoryPriority, MemoryType
from threadkeep.memory.repository import (
    add_memory,
    get_memory,
    list_memories,
    touch_memories,
)
from threadkeep.webui.memory_services import MemoryServices

WS = "test-ws"


def _iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


@pytest.fixture
def services(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    db = MemoryDatabase(ws)
    db.init_schema()
    return MemoryServices(workspace_id=WS, database=db)


def _mem(
    content: str,
    mtype: MemoryType = MemoryType.FACT,
    *,
    importance: float = 0.3,
    decay_rate: float = 0.1,
    created_days_ago: float = 400,
    last_accessed_days_ago: float | None = None,
) -> Memory:
    created = _iso(created_days_ago)
    return Memory(
        id=str(uuid.uuid4()),
        content=content,
        created_at=created,
        updated_at=created,
        type=mtype,
        priority=MemoryPriority.LONG_TERM,
        source="manual",
        importance_score=importance,
        decay_rate=decay_rate,
        last_accessed_at=(
            _iso(last_accessed_days_ago) if last_accessed_days_ago is not None else None
        ),
        scope="global",
        workspace_id=WS,
    )


def _seed(services: MemoryServices, *memories: Memory) -> None:
    with services.database.connect() as conn:
        for memory in memories:
            add_memory(conn, memory)


def _get(services: MemoryServices, memory_id: str) -> Memory:
    with services.database.connect() as conn:
        memory = get_memory(conn, memory_id)
    assert memory is not None
    return memory


# ---------------------------------------------------------------------------
# 衰减公式与豁免
# ---------------------------------------------------------------------------


def test_old_low_importance_is_archived(services):
    memory = _mem("这是一条两个月没用的普通事实")
    _seed(services, memory)

    report = decay.run_consolidation(services.database, workspace_id=WS)

    stored = _get(services, memory.id)
    assert report.stats.archived == 1
    assert report.stats.decayed == 1
    assert stored.expires_at is not None
    assert stored.metadata["decay_archived"]["importance_score"] == 0.3
    # 归档不是删除：行数据仍在。
    with services.database.connect() as conn:
        assert len(list_memories(conn, workspace_id=WS, include_inactive=True)) == 1


def test_archive_does_not_rewrite_updated_at(services):
    """归档只拨过期时间；内容没变，更新时间不能被挪到归档时刻。"""
    memory = _mem("两个月没人提起的一条普通事实")
    _seed(services, memory)
    before = _get(services, memory.id).updated_at

    decay.run_consolidation(services.database, workspace_id=WS)

    stored = _get(services, memory.id)
    assert stored.expires_at is not None
    assert stored.updated_at == before


def test_semantic_dedup_status_is_recorded(services, monkeypatch):
    """向量后端不可用时，盘账审计必须写清「语义去重被跳过」。"""
    from threadkeep.memory.vector import indexer

    monkeypatch.setattr(indexer, "get_active_store", lambda: None)
    _seed(services, _mem("一条普通事实"))

    report = decay.run_consolidation(services.database, workspace_id=WS)

    assert report.semantic_dedup == "skipped:vector_unavailable"
    run = decay.list_recent_runs(services.database, WS, limit=1)[0]
    assert run["semantic_dedup"] == "skipped:vector_unavailable"


def test_preference_is_exempt_from_decay(services):
    memory = _mem("用户偏好简短回复", MemoryType.PREFERENCE)
    _seed(services, memory)

    report = decay.run_consolidation(services.database, workspace_id=WS)

    assert report.stats.decayed == 0
    assert report.stats.archived == 0
    assert _get(services, memory.id).expires_at is None


def test_rule_is_exempt_from_decay(services):
    memory = _mem("先读源码再改代码", MemoryType.RULE)
    _seed(services, memory)

    decay.run_consolidation(services.database, workspace_id=WS)

    assert _get(services, memory.id).expires_at is None


def test_high_importance_is_exempt(services):
    memory = _mem("用户要求永久记住的生日", importance=0.95)
    _seed(services, memory)

    report = decay.run_consolidation(services.database, workspace_id=WS)

    assert report.stats.archived == 0
    assert _get(services, memory.id).expires_at is None


def test_recent_retrieval_raises_effective_score(services):
    memory = _mem("经常被检索的事实", importance=0.5, last_accessed_days_ago=2)
    _seed(services, memory)

    before = decay.effective_importance(memory, now=datetime.now(timezone.utc))
    with services.database.connect() as conn:
        assert touch_memories(conn, [memory.id]) == 1
    touched = _get(services, memory.id)
    after = decay.effective_importance(touched, now=datetime.now(timezone.utc))

    assert touched.access_count == 1
    assert touched.last_accessed_at is not None
    assert after > before
    # 刚被访问 → 不该归档。
    report = decay.run_consolidation(services.database, workspace_id=WS)
    assert report.stats.archived == 0


# ---------------------------------------------------------------------------
# 规则级去重
# ---------------------------------------------------------------------------


def test_identical_rows_merge_into_one_canonical(services):
    low = _mem("用户用 pnpm 安装依赖", importance=0.4)
    high = _mem("用户用 pnpm 安装依赖", importance=0.8)
    _seed(services, low, high)

    report = decay.run_consolidation(services.database, workspace_id=WS)

    canonical = _get(services, high.id)
    duplicate = _get(services, low.id)
    assert report.stats.merged == 1
    assert canonical.superseded_by in (None, "")
    assert duplicate.superseded_by == high.id


# ---------------------------------------------------------------------------
# dry-run 与审计
# ---------------------------------------------------------------------------


def test_dry_run_reports_without_writing(services):
    memory = _mem("预演时不该被归档")
    _seed(services, memory)

    report = decay.run_consolidation(
        services.database, workspace_id=WS, dry_run=True
    )

    assert report.dry_run is True
    assert report.stats.archived == 1
    assert report.archived_preview[0]["id"] == memory.id
    assert _get(services, memory.id).expires_at is None
    # 审计行照常落库，并标记 dry_run。
    runs = decay.list_recent_runs(services.database, WS)
    assert runs and runs[0]["dry_run"] == 1
    assert runs[0]["status"] == "completed"


def test_run_writes_audit_row(services):
    _seed(services, _mem("会被归档的老事实"))

    report = decay.run_consolidation(services.database, workspace_id=WS)

    runs = decay.list_recent_runs(services.database, WS)
    assert runs[0]["run_id"] == report.run_id
    assert runs[0]["archived"] == 1
    assert runs[0]["status"] == "completed"


# ---------------------------------------------------------------------------
# checkpoint 续跑
# ---------------------------------------------------------------------------


def test_interrupted_run_resumes_from_checkpoint(services, monkeypatch):
    first = _mem("第一条老事实", created_days_ago=420)
    second = _mem("第二条老事实", created_days_ago=410)
    third = _mem("第三条老事实", created_days_ago=400)
    _seed(services, first, second, third)

    monkeypatch.setattr(decay, "_SCAN_BATCH", 1)
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    monkeypatch.setattr(decay, "_monotonic", lambda: next(ticks, 100.0))

    first_run = decay.run_consolidation(
        services.database, workspace_id=WS, time_budget_seconds=30
    )
    assert first_run.status == "interrupted"
    assert first_run.stats.archived == 1
    assert first_run.checkpoint.last_id == first.id
    interrupted = decay.latest_interrupted_run(services.database, WS)
    assert interrupted is not None and interrupted["run_id"] == first_run.run_id

    # 续跑：已处理的第一条不重复归档，剩下的继续。
    monkeypatch.setattr(decay, "_monotonic", lambda: 0.0)
    second_run = decay.run_consolidation(
        services.database, workspace_id=WS, time_budget_seconds=30
    )
    assert second_run.status == "completed"
    assert second_run.stats.archived == 2
    assert _get(services, first.id).expires_at is not None
    assert _get(services, second.id).expires_at is not None
    assert _get(services, third.id).expires_at is not None


# ---------------------------------------------------------------------------
# MEMORY.md 预算：规则优先保留
# ---------------------------------------------------------------------------


def test_memory_md_trims_facts_before_rules():
    """超 1500 字符时规则段仍在，尾部事实段被裁。"""
    lifecycle = MemoryLifecycle.__new__(MemoryLifecycle)
    rule = _mem(
        "规则：任何写操作前必须确认目标路径，禁止无确认的批量删除",
        MemoryType.RULE,
        importance=0.6,
    )
    facts = [
        _mem(
            f"事实 {index}：" + "这是一条很长的项目背景说明。" * 40,
            MemoryType.FACT,
            importance=0.5,
        )
        for index in range(20)
    ]

    rendered = lifecycle._render_export([*facts, rule], None)

    assert len(rendered) <= MEMORY_MD_MAX_CHARS
    assert "## 规则" in rendered
    assert "禁止无确认的批量删除" in rendered
    assert "超出字符上限" in rendered


# ---------------------------------------------------------------------------
# 多工作区盘账：每日 job 覆盖库内全部作用域
# ---------------------------------------------------------------------------


def test_run_consolidation_for_all_workspaces_covers_each_scope(services):
    other = replace(_mem("另一个工作区两个月没用的普通事实"), workspace_id="other-ws")
    local = replace(_mem("本工作区两个月没用的普通事实"), workspace_id=WS)
    _seed(services, local, other)

    results = decay.run_consolidation_for_all_workspaces(services.database)
    by_ws = dict(results)

    assert set(by_ws) >= {WS, "other-ws", "default"}
    assert by_ws[WS].stats.archived == 1
    assert by_ws["other-ws"].stats.archived == 1


def test_run_consolidation_for_all_workspaces_accepts_explicit_ids(services):
    local = replace(_mem("本工作区两个月没用的普通事实"), workspace_id=WS)
    _seed(services, local)

    results = decay.run_consolidation_for_all_workspaces(
        services.database, workspace_ids=[WS], include_global=False
    )

    assert [ws for ws, _ in results] == [WS]
    assert results[0][1].stats.archived == 1


# ---------------------------------------------------------------------------
# engram 式复核排期：到期只是待复核，不直接归档
# ---------------------------------------------------------------------------


def test_young_fact_is_not_review_due_or_archived(services):
    memory = _mem("刚记不久的普通事实", importance=0.3, created_days_ago=30)
    _seed(services, memory)

    report = decay.run_consolidation(services.database, workspace_id=WS)

    assert report.stats.review_due == 0
    assert report.stats.archived == 0
    assert _get(services, memory.id).expires_at is None


def test_old_fact_is_review_due_before_archive_threshold(services):
    #  importance 0.9 以下、到期但留存仍高于阈值 → 待复核而不归档。
    memory = _mem("到期但还值得保留的事实", importance=0.8, created_days_ago=200)
    _seed(services, memory)

    report = decay.run_consolidation(services.database, workspace_id=WS)

    assert report.stats.review_due == 1
    assert report.stats.archived == 0
    assert _get(services, memory.id).expires_at is None


def test_exempt_rule_still_counts_as_review_due(services):
    """豁免只免归档，不免到期：规则到期也要进「待复核」。"""
    memory = _mem("每周五 18:00 发布", MemoryType.RULE, importance=0.55, created_days_ago=400)
    _seed(services, memory)

    report = decay.run_consolidation(services.database, workspace_id=WS)

    assert report.stats.processed == 1
    assert report.stats.review_due == 1
    assert report.stats.archived == 0
    assert _get(services, memory.id).expires_at is None


def test_mark_reviewed_resets_schedule(services):
    memory = _mem("需要复核的老事实", importance=0.3, created_days_ago=400)
    _seed(services, memory)

    with services.database.connect() as conn:
        assert decay.mark_reviewed(conn, memory.id) is True

    stored = _get(services, memory.id)
    assert stored.last_reviewed_at is not None
    assert stored.review_after is not None
    report = decay.run_consolidation(services.database, workspace_id=WS)
    assert report.stats.archived == 0
    assert report.stats.review_due == 0


# ---------------------------------------------------------------------------
# 复核排期接线：写入即排期、复核重置、恢复旧规则误归档
# ---------------------------------------------------------------------------


def test_new_memory_gets_review_schedule_on_write(services):
    memory = _mem("新写入的事实", importance=0.5, created_days_ago=1)
    _seed(services, memory)

    stored = _get(services, memory.id)
    assert stored.review_after
    # 复核期以创建时间为基点：1 天前创建的 fact → 约 180 天后到期。
    due = datetime.fromisoformat(stored.review_after)
    assert 175 <= (due - datetime.now(timezone.utc)).days <= 181


def test_mark_reviewed_resets_schedule_and_clears_due(services):
    memory = _mem("需要复核的事实", importance=0.5, created_days_ago=200)
    _seed(services, memory)
    assert decay.review_due(_get(services, memory.id), now=datetime.now(timezone.utc))

    with services.database.connect() as conn:
        assert decay.mark_reviewed(conn, memory.id) is True

    reviewed = _get(services, memory.id)
    assert reviewed.last_reviewed_at is not None
    assert reviewed.review_after > datetime.now(timezone.utc).isoformat()
    assert decay.review_due(reviewed, now=datetime.now(timezone.utc)) is False


def test_mark_reviewed_refreshes_last_accessed_at(services):
    """复核 = 一次显式引用，留存起点必须跟着走。"""
    memory = _mem(
        "半年前引用过的事实",
        importance=0.5,
        created_days_ago=300,
        last_accessed_days_ago=200,
    )
    _seed(services, memory)
    before = _get(services, memory.id).last_accessed_at

    with services.database.connect() as conn:
        assert decay.mark_reviewed(conn, memory.id) is True

    after = _get(services, memory.id).last_accessed_at
    assert after is not None and before is not None and after > before


def test_restore_archived_brings_memory_back(services):
    memory = _mem("两个月没人提起的一条普通事实", importance=0.3, created_days_ago=400)
    _seed(services, memory)
    report = decay.run_consolidation(services.database, workspace_id=WS)
    assert report.stats.archived == 1
    assert _get(services, memory.id).expires_at is not None

    with services.database.connect() as conn:
        assert decay.restore_archived(conn, memory.id) is True

    restored = _get(services, memory.id)
    assert restored.expires_at is None
    assert "decay_archived" not in restored.metadata
    assert restored.metadata["decay_restored"]["importance_score"] == 0.3
    assert restored.last_reviewed_at is not None
    # 恢复 = 重新排一个完整周期，下一轮盘账不应立刻再次到期。
    again = decay.run_consolidation(services.database, workspace_id=WS)
    assert again.stats.review_due == 0
    assert again.stats.archived == 0


def test_restore_archived_is_noop_for_live_rows(services):
    memory = _mem("还活着的普通事实", importance=0.5, created_days_ago=10)
    _seed(services, memory)

    with services.database.connect() as conn:
        assert decay.restore_archived(conn, memory.id) is True
        assert decay.restore_archived(conn, "missing-id") is False

    assert _get(services, memory.id).expires_at is None


def test_restore_legacy_archives_only_touches_old_rule_rows(services):
    legacy = _mem("旧规则误归档的事实", importance=0.3, created_days_ago=400)
    _seed(services, legacy)
    with services.database.connect() as conn:
        conn.execute(
            "UPDATE memories SET expires_at = ?, metadata = ? WHERE id = ?",
            (
                _iso(1),
                json.dumps(
                    {"decay_archived": {"at": _iso(1), "importance_score": 0.3, "decay_rate": 0.1}},
                    ensure_ascii=False,
                ),
                legacy.id,
            ),
        )

    stats = decay.restore_legacy_archives(services.database, workspace_id=WS)
    assert stats == {"scanned": 1, "restored": 1}

    restored = _get(services, legacy.id)
    assert restored.expires_at is None
    assert "decay_archived" not in restored.metadata
    assert restored.metadata["decay_restored"]["importance_score"] == 0.3


def test_restore_legacy_archives_skips_new_rule_rows(services):
    memory = _mem("新规则归档的事实", importance=0.3, created_days_ago=400)
    _seed(services, memory)
    with services.database.connect() as conn:
        conn.execute(
            "UPDATE memories SET expires_at = ?, metadata = ? WHERE id = ?",
            (
                _iso(1),
                json.dumps(
                    {"decay_archived": {"at": _iso(1), "effective_importance": 0.01}},
                    ensure_ascii=False,
                ),
                memory.id,
            ),
        )

    stats = decay.restore_legacy_archives(services.database, workspace_id=WS)
    assert stats["restored"] == 0
    assert _get(services, memory.id).expires_at is not None


# ---------------------------------------------------------------------------
# 变更流水 memory_change_log（有迹可循）
# ---------------------------------------------------------------------------


def _changes(services: MemoryServices) -> list[dict]:
    with services.database.connect() as conn:
        rows = conn.execute(
            "SELECT action, memory_id, canonical_id, source FROM memory_change_log "
            "WHERE workspace_id = ? ORDER BY id",
            (WS,),
        ).fetchall()
    return [dict(r) for r in rows]


def test_consolidation_writes_change_log_for_merge_and_archive(services):
    dup_a = _mem("完全重复的偏好事实", importance=0.5, created_days_ago=10)
    dup_b = _mem("完全重复的偏好事实", importance=0.9, created_days_ago=10)
    stale = _mem("长期未用且到期的事实", importance=0.2, created_days_ago=400)
    _seed(services, dup_a, dup_b, stale)
    with services.database.connect() as conn:
        conn.execute(
            "UPDATE memories SET review_after = ? WHERE id = ?", (_iso(2), stale.id)
        )

    report = decay.run_consolidation(services.database, workspace_id=WS)
    assert report.stats.merged == 1
    assert report.stats.archived == 1

    changes = _changes(services)
    merge_rows = [c for c in changes if c["action"] == "merge"]
    archive_rows = [c for c in changes if c["action"] == "archive"]
    assert len(merge_rows) == 1
    assert merge_rows[0]["canonical_id"] == dup_b.id  # 重要性更高的保留
    assert merge_rows[0]["memory_id"] == dup_a.id
    assert len(archive_rows) == 1
    assert archive_rows[0]["memory_id"] == stale.id
    # report.changes 与流水一致（供通知渲染）
    actions = sorted(c["action"] for c in report.changes)
    assert actions == ["archive", "merge"]


def test_dry_run_writes_no_change_log(services):
    dup_a = _mem("重复的事实", importance=0.5, created_days_ago=10)
    dup_b = _mem("重复的事实", importance=0.9, created_days_ago=10)
    _seed(services, dup_a, dup_b)

    report = decay.run_consolidation(services.database, workspace_id=WS, dry_run=True)
    assert report.stats.merged == 1
    assert _changes(services) == []  # 预演不落库
