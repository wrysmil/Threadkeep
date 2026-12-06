"""复盘建议：只产建议、不改写正文，采纳时才落库。

两条复盘任务（记忆复盘 / 技能复盘）共用这张表：``review_kind`` 区分来源，
``target_kind`` 决定采纳时写到哪里——热记忆、项目档案（新建或增补）或记忆空间。
同一证据的同一结论用 ``dedupe_key`` 去重，重复运行不会重复产建议。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from typing import Any, Callable, Iterable, Sequence

from threadkeep.memory.documents import (
    create_document,
    get_document,
    update_document,
)
from threadkeep.memory.lifecycle import MemoryLifecycle
from threadkeep.memory.models import Memory, MemoryPriority, MemoryType, ReviewSuggestion
from threadkeep.memory.repository import add_memory

logger = logging.getLogger(__name__)

STATUS_PENDING = 'pending'
STATUS_ACCEPTED = 'accepted'
STATUS_REJECTED = 'rejected'
STATUS_SUPERSEDED = 'superseded'

TARGET_HOT_MEMORY = 'hot_memory'
TARGET_DOCUMENT = 'document'
TARGET_SPACE = 'space'
TARGET_SKILL = 'skill'

REVIEW_MEMORY = 'memory'
REVIEW_SKILL = 'skill'

_SELECT = 'SELECT * FROM review_suggestions'


def _now() -> str:
    from threadkeep.memory.models import _default_now

    return _default_now()


def dedupe_key_for(*parts: str) -> str:
    payload = '\u0000'.join(part or '' for part in parts)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:32]


def record_suggestion(
    conn: Any,
    *,
    workspace_id: str,
    review_kind: str,
    target_kind: str,
    title: str,
    content: str,
    rationale: str = '',
    confidence: float = 0.5,
    session_id: str = '',
    turn_id: str = '',
    target_document_id: str = '',
    evidence: dict[str, Any] | None = None,
    source_turn_ids: Sequence[str] | None = None,
    model: str = '',
    dedupe_parts: Sequence[str] | None = None,
) -> tuple[ReviewSuggestion, bool]:
    """写入一条待审建议；同 ``dedupe_key`` 已存在时返回已存在行。

    返回 ``(suggestion, created)``，``created=False`` 表示命中去重。
    """
    clean_title = (title or '').strip()
    clean_content = (content or '').strip()
    if not clean_content:
        raise ValueError('复盘建议内容不能为空')
    key = dedupe_key_for(
        *(dedupe_parts or (review_kind, target_kind, clean_title, clean_content))
    )
    existing = conn.execute(
        'SELECT * FROM review_suggestions WHERE workspace_id = ? AND dedupe_key = ?',
        (workspace_id or 'default', key),
    ).fetchone()
    if existing is not None:
        return ReviewSuggestion.from_row(existing), False
    suggestion = ReviewSuggestion(
        id=f'review-{uuid.uuid4().hex}',
        workspace_id=workspace_id or 'default',
        review_kind=review_kind,
        session_id=session_id or '',
        turn_id=turn_id or '',
        target_kind=target_kind,
        target_document_id=target_document_id or '',
        title=clean_title[:120],
        content=clean_content,
        rationale=(rationale or '').strip(),
        confidence=max(0.0, min(1.0, float(confidence))),
        status=STATUS_PENDING,
        dedupe_key=key,
        evidence=dict(evidence or {}),
        source_turn_ids=list(source_turn_ids or []),
        model=model or '',
        created_at=_now(),
    )
    conn.execute(
        """
        INSERT INTO review_suggestions (
            id, workspace_id, review_kind, session_id, turn_id, target_kind,
            target_document_id, title, content, rationale, confidence, status,
            dedupe_key, evidence, source_turn_ids, model, created_at, reviewed_at,
            applied_memory_id, applied_document_id
        ) VALUES (
            :id, :workspace_id, :review_kind, :session_id, :turn_id, :target_kind,
            :target_document_id, :title, :content, :rationale, :confidence, :status,
            :dedupe_key, :evidence, :source_turn_ids, :model, :created_at, :reviewed_at,
            :applied_memory_id, :applied_document_id
        )
        """,
        suggestion.to_row(),
    )
    return suggestion, True


def get_suggestion(conn: Any, suggestion_id: str) -> ReviewSuggestion | None:
    row = conn.execute(
        f'{_SELECT} WHERE id = ?', (suggestion_id,)
    ).fetchone()
    return ReviewSuggestion.from_row(row) if row else None


def list_suggestions(
    conn: Any,
    *,
    workspace_id: str | None = None,
    status: str | None = None,
    review_kind: str | None = None,
    limit: int = 50,
) -> list[ReviewSuggestion]:
    clauses: list[str] = []
    params: list[Any] = []
    if workspace_id:
        clauses.append('workspace_id = ?')
        params.append(workspace_id)
    if status:
        clauses.append('status = ?')
        params.append(status)
    if review_kind:
        clauses.append('review_kind = ?')
        params.append(review_kind)
    where = f'WHERE {" AND ".join(clauses)}' if clauses else ''
    params.append(max(1, min(int(limit), 200)))
    rows = conn.execute(
        f'{_SELECT} {where} ORDER BY created_at DESC LIMIT ?', params
    ).fetchall()
    return [ReviewSuggestion.from_row(row) for row in rows]


def suggestion_payload(suggestion: ReviewSuggestion) -> dict[str, Any]:
    return {
        'id': suggestion.id,
        'workspace_id': suggestion.workspace_id,
        'review_kind': suggestion.review_kind,
        'session_id': suggestion.session_id,
        'turn_id': suggestion.turn_id,
        'target_kind': suggestion.target_kind,
        'target_document_id': suggestion.target_document_id,
        'title': suggestion.title,
        'content': suggestion.content,
        'rationale': suggestion.rationale,
        'confidence': suggestion.confidence,
        'status': suggestion.status,
        'evidence': dict(suggestion.evidence),
        'source_turn_ids': list(suggestion.source_turn_ids),
        'model': suggestion.model,
        'created_at': suggestion.created_at,
        'reviewed_at': suggestion.reviewed_at,
        'applied_memory_id': suggestion.applied_memory_id,
        'applied_document_id': suggestion.applied_document_id,
    }


def _apply_skill(conn, services: Any, suggestion: ReviewSuggestion) -> str:
    """把技能建议写回 SKILL.md；采纳逻辑复用 skill_evolution 的版本记录。"""
    from threadkeep.agent import skill_evolution

    skill_name = suggestion.evidence.get('skill_name') if isinstance(suggestion.evidence, dict) else None
    if not isinstance(skill_name, str) or not skill_name:
        raise ValueError('技能建议缺少 skill_name')
    version = skill_evolution.adopt_skill(
        conn,
        workspace_root=services.database.workspace,
        skill_name=skill_name,
        content=suggestion.content,
        note='采纳复盘建议',
        workspace_id=suggestion.workspace_id,
    )
    return f"{skill_name}@v{version['version']}"


def accept_suggestion(
    services: Any,
    suggestion_id: str,
    *,
    expected_document_version: int | None = None,
    document_title: str | None = None,
) -> dict[str, Any]:
    """采纳建议：热记忆落一条、档案新建或增补，然后标记 accepted。"""
    with services.database.connect() as conn:
        suggestion = get_suggestion(conn, suggestion_id)
        if suggestion is None or suggestion.workspace_id != services.workspace_id:
            raise LookupError(f'复盘建议不存在：{suggestion_id}')
        if suggestion.status != STATUS_PENDING:
            raise ValueError(f'复盘建议已处理：{suggestion.status}')
        applied_memory_id = ''
        applied_document_id = ''
        if suggestion.target_kind in {TARGET_HOT_MEMORY, TARGET_SPACE}:
            applied_memory_id = _apply_memory(conn, services, suggestion)
        elif suggestion.target_kind == TARGET_DOCUMENT:
            applied_document_id = _apply_document(
                conn,
                suggestion,
                expected_version=expected_document_version,
                title=document_title,
            )
        elif suggestion.target_kind == TARGET_SKILL:
            applied_document_id = _apply_skill(conn, services, suggestion)
        else:  # pragma: no cover - 防御分支
            raise ValueError(f'未知建议目标：{suggestion.target_kind}')
        reviewed_at = _now()
        conn.execute(
            'UPDATE review_suggestions SET status = ?, reviewed_at = ?, '
            'applied_memory_id = ?, applied_document_id = ? WHERE id = ?',
            (
                STATUS_ACCEPTED,
                reviewed_at,
                applied_memory_id,
                applied_document_id,
                suggestion.id,
            ),
        )
    if applied_memory_id:
        _refresh_projection(services)
    return {
        'suggestion': suggestion_payload(
            ReviewSuggestion.from_row(
                {
                    **suggestion.to_row(),
                    'status': STATUS_ACCEPTED,
                    'reviewed_at': reviewed_at,
                    'applied_memory_id': applied_memory_id,
                    'applied_document_id': applied_document_id,
                }
            )
        ),
        'memory_id': applied_memory_id,
        'document_id': applied_document_id,
    }


def reject_suggestion(services: Any, suggestion_id: str, *, reason: str = '') -> dict[str, Any]:
    with services.database.connect() as conn:
        suggestion = get_suggestion(conn, suggestion_id)
        if suggestion is None or suggestion.workspace_id != services.workspace_id:
            raise LookupError(f'复盘建议不存在：{suggestion_id}')
        if suggestion.status != STATUS_PENDING:
            raise ValueError(f'复盘建议已处理：{suggestion.status}')
        reviewed_at = _now()
        evidence = dict(suggestion.evidence)
        if reason:
            evidence['reject_reason'] = reason
        conn.execute(
            'UPDATE review_suggestions SET status = ?, reviewed_at = ?, evidence = ? WHERE id = ?',
            (STATUS_REJECTED, reviewed_at, json.dumps(evidence, ensure_ascii=False), suggestion.id),
        )
    return {'suggestion_id': suggestion_id, 'status': STATUS_REJECTED}


def _apply_memory(conn: Any, services: Any, suggestion: ReviewSuggestion) -> str:
    memory_id = str(uuid.uuid4())
    now = _now()
    target_space_id = ''
    if suggestion.target_kind == TARGET_SPACE:
        from threadkeep.memory.repository import ensure_default_space

        space = ensure_default_space(conn, suggestion.workspace_id)
        target_space_id = space.id
    memory = Memory(
        id=memory_id,
        content=suggestion.content,
        type=MemoryType.RULE,
        priority=MemoryPriority.LONG_TERM,
        importance_score=max(0.3, suggestion.confidence),
        tags=['复盘建议'],
        metadata={
            'provenance': {
                'generation_method': 'review',
                'trigger_mode': 'review',
                'trigger_reason': suggestion.review_kind,
                'suggestion_id': suggestion.id,
            },
            'hot_member': suggestion.target_kind == TARGET_HOT_MEMORY,
        },
        source='manual',
        workspace_id=suggestion.workspace_id,
        space_id=target_space_id,
        created_at=now,
        updated_at=now,
    )
    add_memory(conn, memory)
    try:
        from threadkeep.memory.vector.indexer import index_memory_best_effort

        index_memory_best_effort(memory)
    except Exception:  # pragma: no cover - 索引失败不该阻断采纳
        logger.warning('review suggestion indexing failed: {}', memory_id, exc_info=True)
    return memory_id


def _apply_document(
    conn: Any,
    suggestion: ReviewSuggestion,
    *,
    expected_version: int | None,
    title: str | None,
) -> str:
    target_id = suggestion.target_document_id
    if target_id:
        current = get_document(conn, target_id)
        if current is None or current.workspace_id != suggestion.workspace_id:
            raise LookupError(f'项目档案不存在：{target_id}')
        version = expected_version if expected_version is not None else current.version
        merged_body = current.body
        if not merged_body:
            merged_body = suggestion.content
        elif suggestion.content not in merged_body:
            merged_body = f'{merged_body}\n\n{suggestion.content}'
        updated = update_document(
            conn,
            target_id,
            expected_version=version,
            title=title or current.title,
            body=merged_body,
            summary=suggestion.title or current.summary,
            author='review',
            note=f'复盘建议 {suggestion.id}',
        )
        return updated.id
    document = create_document(
        conn,
        workspace_id=suggestion.workspace_id,
        title=(title or suggestion.title or '项目档案').strip(),
        summary=suggestion.title,
        body=suggestion.content,
        tags=['复盘建议'],
        source_session_id=suggestion.session_id,
        source_turn_id=suggestion.turn_id,
        author='review',
        note=f'复盘建议 {suggestion.id}',
    )
    return document.id


def _refresh_projection(services: Any) -> None:
    try:
        MemoryLifecycle.for_workspace(
            services.workspace_id, services
        ).refresh_memory_md_sync(services.workspace_id)
    except Exception:  # pragma: no cover - 投影失败只记日志
        logger.warning('refresh MEMORY.md after review accept failed', exc_info=True)


# ----- 记忆复盘的默认启发式生成器 -----
#
# 真实部署里这一步应交给模型；这里给出确定性实现，便于在无模型环境下运行与
# 测试。生成器是注入点：调用方可以传入自己的 ``Callable[[dict], list[dict]]``。


def heuristic_memory_review(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """从回合证据里提取「约束/决策」与「稳定规则」两类建议。"""
    suggestions: list[dict[str, Any]] = []
    constraints = _as_str_list(evidence.get('constraints'))
    decisions = _as_str_list(evidence.get('decisions'))
    corrections = _as_str_list(evidence.get('corrections'))
    if decisions or constraints:
        lines = [f'- {item}' for item in [*decisions, *constraints]]
        body = '## 决策与约束\n\n' + '\n'.join(lines)
        title = _title_from(decisions[0] if decisions else constraints[0])
        suggestions.append(
            {
                'target_kind': TARGET_DOCUMENT,
                'title': title,
                'content': body,
                'rationale': '回合中出现可复用的决策或约束，适合沉淀为项目档案',
                'confidence': 0.7,
            }
        )
    if corrections:
        rule = corrections[0]
        suggestions.append(
            {
                'target_kind': TARGET_HOT_MEMORY,
                'title': _title_from(rule),
                'content': rule,
                'rationale': '用户在回合中纠正过该行为，属于应长期遵守的规则',
                'confidence': 0.65,
            }
        )
    return suggestions


def _as_str_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, Iterable):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _title_from(text: str, *, limit: int = 40) -> str:
    single = ' '.join(str(text).split())
    return single[:limit]


def run_memory_review(
    services: Any,
    *,
    session_id: str,
    turn_id: str,
    evidence: dict[str, Any],
    generator: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None,
    model: str = '',
) -> list[dict[str, Any]]:
    """跑一次记忆复盘：生成建议并落库，返回新产生的建议（去重后的跳过）。"""
    produce = generator or heuristic_memory_review
    produced = produce(dict(evidence or {}))
    recorded: list[dict[str, Any]] = []
    with services.database.connect() as conn:
        for item in produced:
            target_kind = str(item.get('target_kind') or TARGET_HOT_MEMORY)
            if target_kind not in {TARGET_HOT_MEMORY, TARGET_DOCUMENT, TARGET_SPACE}:
                continue
            suggestion, created = record_suggestion(
                conn,
                workspace_id=services.workspace_id,
                review_kind=REVIEW_MEMORY,
                target_kind=target_kind,
                title=str(item.get('title') or ''),
                content=str(item.get('content') or ''),
                rationale=str(item.get('rationale') or ''),
                confidence=float(item.get('confidence') or 0.5),
                session_id=session_id,
                turn_id=turn_id,
                target_document_id=str(item.get('target_document_id') or ''),
                evidence=dict(evidence or {}),
                source_turn_ids=[turn_id] if turn_id else [],
                model=model,
            )
            if created:
                recorded.append(suggestion_payload(suggestion))
    return recorded
