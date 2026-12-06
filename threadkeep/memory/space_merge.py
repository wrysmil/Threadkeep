"""记忆空间实体合并：预览、幂等导入、保留源、账本撤销。

设计要点（对齐 spec §5）：

- **保留源**：合并只把条目复制到目标空间，绝不删除源空间里的任何记忆。
  源空间之后是否停用由用户决定（停用只影响新写入与召回）。
- **幂等**：每条导入的副本都带 ``metadata.merge``（源空间 + 源记忆 id），
  重复执行同一次合并时先按该指纹去重，不会产生重复副本。
- **账本**：每次合并落一条 ``space_merge_runs``，逐条记录
  ``created`` / ``deduped``；撤销时只删除该次运行创建的副本，源数据不动。
- **同空间去重**：目标空间里已存在正文完全相同的记忆时记 ``deduped``，
  不重复导入。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from loguru import logger

from threadkeep.memory import repository as memory_repo
from threadkeep.memory.context import is_manual_note_record
from threadkeep.memory.models import Memory

MERGE_RUN_STATUS_APPLIED = 'applied'
MERGE_RUN_STATUS_REVERTED = 'reverted'

ACTION_CREATED = 'created'
ACTION_DEDUPED = 'deduped'

MERGE_METADATA_KEY = 'merge'
MAX_MERGE_ITEMS = 5000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


@dataclass
class MergeItem:
    source_memory_id: str
    action: str
    target_memory_id: str = ''
    content: str = ''
    content_sha256: str = ''
    target_updated_at: str = ''


@dataclass
class MergeReport:
    id: str = ''
    workspace_id: str = ''
    source_space_id: str = ''
    source_space_name: str = ''
    target_space_id: str = ''
    target_space_name: str = ''
    dry_run: bool = True
    status: str = MERGE_RUN_STATUS_APPLIED
    items: list[MergeItem] = field(default_factory=list)
    created_at: str = ''

    @property
    def created_count(self) -> int:
        return sum(1 for item in self.items if item.action == ACTION_CREATED)

    @property
    def deduped_count(self) -> int:
        return sum(1 for item in self.items if item.action == ACTION_DEDUPED)

    def to_payload(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'workspace_id': self.workspace_id,
            'source_space_id': self.source_space_id,
            'source_space_name': self.source_space_name,
            'target_space_id': self.target_space_id,
            'target_space_name': self.target_space_name,
            'dry_run': self.dry_run,
            'status': self.status,
            'created_at': self.created_at,
            'total': len(self.items),
            'created_count': self.created_count,
            'deduped_count': self.deduped_count,
            'items': [
                {
                    'source_memory_id': item.source_memory_id,
                    'target_memory_id': item.target_memory_id,
                    'action': item.action,
                    'content': item.content[:200],
                }
                for item in self.items
            ],
        }


def _validate_spaces(conn, workspace_id: str, source_space_id: str, target_space_id: str):
    if not source_space_id or not target_space_id:
        raise ValueError('需要指定源空间与目标空间')
    if source_space_id == target_space_id:
        raise ValueError('源空间与目标空间不能相同')
    source = memory_repo.get_memory_space(conn, source_space_id)
    target = memory_repo.get_memory_space(conn, target_space_id)
    if source is None:
        raise LookupError(f'源空间不存在：{source_space_id}')
    if target is None:
        raise LookupError(f'目标空间不存在：{target_space_id}')
    for space, label in ((source, '源空间'), (target, '目标空间')):
        if space.workspace_id != workspace_id:
            raise ValueError(f'{label}不属于当前工作区')
    if not target.enabled:
        raise ValueError('目标空间已停用，无法合并')
    return source, target


def _list_space_memories(conn, *, workspace_id: str, space_id: str) -> list[Memory]:
    rows = conn.execute(
        'SELECT * FROM memories WHERE workspace_id = ? AND space_id = ? '
        'ORDER BY created_at ASC LIMIT ?',
        (workspace_id, space_id, MAX_MERGE_ITEMS + 1),
    ).fetchall()
    if len(rows) > MAX_MERGE_ITEMS:
        raise ValueError(f'单次合并上限 {MAX_MERGE_ITEMS} 条，请分批处理')
    return [
        memory
        for memory in (memory_repo._row_to_memory(row) for row in rows)
        if not is_manual_note_record(memory.id)
    ]


def _existing_contents(conn, *, workspace_id: str, space_id: str) -> dict[str, str]:
    rows = conn.execute(
        'SELECT id, content FROM memories WHERE workspace_id = ? AND space_id = ?',
        (workspace_id, space_id),
    ).fetchall()
    return {str(row['content']): str(row['id']) for row in rows}


def _already_imported(conn, *, workspace_id: str, target_space_id: str) -> dict[str, str]:
    """目标空间里已有的 (源空间, 源记忆) 指纹 → 副本 id。"""
    rows = conn.execute(
        "SELECT id, json_extract(metadata, '$.merge.source_memory_id') AS source_memory_id "
        'FROM memories WHERE workspace_id = ? AND space_id = ? '
        "AND json_extract(metadata, '$.merge.source_memory_id') IS NOT NULL",
        (workspace_id, target_space_id),
    ).fetchall()
    return {
        str(row['source_memory_id']): str(row['id'])
        for row in rows
        if row['source_memory_id']
    }


def merge_spaces(
    services,
    *,
    source_space_id: str,
    target_space_id: str,
    dry_run: bool = True,
) -> MergeReport:
    """把源空间的记忆复制到目标空间；``dry_run`` 只预览不落库。"""
    workspace_id = services.workspace_id
    report = MergeReport(
        workspace_id=workspace_id,
        source_space_id=source_space_id,
        target_space_id=target_space_id,
        dry_run=dry_run,
        created_at=_now(),
    )
    with services.database.connect() as conn:
        source, target = _validate_spaces(conn, workspace_id, source_space_id, target_space_id)
        report.source_space_name = source.name
        report.target_space_name = target.name
        memories = _list_space_memories(conn, workspace_id=workspace_id, space_id=source_space_id)
        existing = _existing_contents(conn, workspace_id=workspace_id, space_id=target_space_id)
        imported = _already_imported(conn, workspace_id=workspace_id, target_space_id=target_space_id)

        for memory in memories:
            target_id = imported.get(memory.id, '') or existing.get(memory.content, '')
            if target_id:
                report.items.append(
                    MergeItem(
                        source_memory_id=memory.id,
                        target_memory_id=target_id,
                        action=ACTION_DEDUPED,
                        content=memory.content,
                    )
                )
                continue
            report.items.append(
                MergeItem(
                    source_memory_id=memory.id,
                    action=ACTION_CREATED,
                    content=memory.content,
                )
            )

        if dry_run:
            return report

        for item, memory in zip(report.items, memories, strict=True):
            if item.action != ACTION_CREATED:
                continue
            copy = _copy_memory(memory, target_space_id=target.id)
            memory_repo.add_memory(conn, copy)
            item.target_memory_id = copy.id
            item.content_sha256 = _sha256(copy.content)
            item.target_updated_at = copy.updated_at
            existing[copy.content] = copy.id
            imported[memory.id] = copy.id

        report.id = f'spm-{uuid.uuid4().hex}'
        _store_run(conn, report)
        conn.commit()

    logger.info(
        'space merge: workspace={} {} -> {} created={} deduped={}',
        workspace_id,
        source_space_id,
        target_space_id,
        report.created_count,
        report.deduped_count,
    )
    return report


def _copy_memory(memory: Memory, *, target_space_id: str) -> Memory:
    metadata = dict(memory.metadata)
    metadata[MERGE_METADATA_KEY] = {
        'source_space_id': memory.space_id,
        'source_memory_id': memory.id,
        'merged_at': _now(),
        'content_sha256': _sha256(memory.content),
    }
    metadata['index_state'] = 'pending'
    metadata['hot_member'] = False
    return Memory(
        id=f'mem-{uuid.uuid4().hex}',
        content=memory.content,
        created_at=_now(),
        updated_at=_now(),
        type=memory.type,
        priority=memory.priority,
        source='space_merge',
        importance_score=memory.importance_score,
        access_count=memory.access_count,
        last_accessed_at=memory.last_accessed_at,
        tags=list(memory.tags),
        subject=memory.subject,
        predicate=memory.predicate,
        confidence=memory.confidence,
        decay_rate=memory.decay_rate,
        expires_at=memory.expires_at,
        superseded_by=memory.superseded_by,
        source_episode_id=memory.source_episode_id,
        scope=memory.scope,
        scope_owner=memory.scope_owner,
        agent_id=memory.agent_id,
        user_id=memory.user_id,
        workspace_id=memory.workspace_id,
        space_id=target_space_id,
        metadata=metadata,
    )


def _store_run(conn, report: MergeReport) -> None:
    conn.execute(
        'INSERT INTO space_merge_runs '
        '(id, workspace_id, source_space_id, target_space_id, status, totals, ledger, created_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (
            report.id,
            report.workspace_id,
            report.source_space_id,
            report.target_space_id,
            report.status,
            json.dumps(
                {
                    'total': len(report.items),
                    'created': report.created_count,
                    'deduped': report.deduped_count,
                },
                ensure_ascii=False,
            ),
            json.dumps(
                [
                    {
                        'source_memory_id': item.source_memory_id,
                        'target_memory_id': item.target_memory_id,
                        'action': item.action,
                        'content_sha256': item.content_sha256,
                        'target_updated_at': item.target_updated_at,
                    }
                    for item in report.items
                ],
                ensure_ascii=False,
            ),
            report.created_at,
        ),
    )


def list_merge_runs(conn, *, workspace_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute(
        'SELECT id, workspace_id, source_space_id, target_space_id, status, totals, created_at, '
        'reverted_at FROM space_merge_runs WHERE workspace_id = ? '
        'ORDER BY created_at DESC LIMIT ?',
        (workspace_id, limit),
    ).fetchall()
    runs: list[dict[str, Any]] = []
    for row in rows:
        totals = row['totals']
        try:
            totals_payload = json.loads(totals) if isinstance(totals, str) else (totals or {})
        except ValueError:
            totals_payload = {}
        runs.append(
            {
                'id': row['id'],
                'workspace_id': row['workspace_id'],
                'source_space_id': row['source_space_id'],
                'target_space_id': row['target_space_id'],
                'status': row['status'],
                'totals': totals_payload,
                'created_at': row['created_at'],
                'reverted_at': row['reverted_at'],
            }
        )
    return runs


def revert_merge(services, run_id: str) -> dict[str, Any]:
    """撤销一次合并：删掉该次运行创建的副本，源空间数据不动。"""
    with services.database.connect() as conn:
        row = conn.execute(
            'SELECT id, workspace_id, status, ledger FROM space_merge_runs WHERE id = ?',
            (run_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f'合并记录不存在：{run_id}')
        if row['workspace_id'] != services.workspace_id:
            raise ValueError('合并记录不属于当前工作区')
        if row['status'] == MERGE_RUN_STATUS_REVERTED:
            raise ValueError('该次合并已撤销')
        ledger = row['ledger']
        try:
            items = json.loads(ledger) if isinstance(ledger, str) else (ledger or [])
        except ValueError:
            items = []
        removed = 0
        conflicts: list[str] = []
        for item in items:
            if not isinstance(item, dict) or item.get('action') != ACTION_CREATED:
                continue
            target_id = item.get('target_memory_id')
            if not isinstance(target_id, str) or not target_id:
                continue
            memory = memory_repo.get_memory(conn, target_id)
            if memory is None:
                continue
            # 只删「还是那次合并写进去的原样副本」。源指纹、正文或更新时间
            # 任一变化都说明副本被后续编辑过，保留并报告冲突。
            merge_meta = (memory.metadata or {}).get(MERGE_METADATA_KEY) or {}
            if merge_meta.get('source_memory_id') != item.get('source_memory_id'):
                conflicts.append(target_id)
                continue
            expected_hash = item.get('content_sha256') or str(
                merge_meta.get('content_sha256') or ''
            )
            if not expected_hash or _sha256(memory.content) != expected_hash:
                conflicts.append(target_id)
                continue
            expected_updated = item.get('target_updated_at') or ''
            if expected_updated and memory.updated_at != expected_updated:
                conflicts.append(target_id)
                continue
            memory_repo.delete_memory(conn, target_id)
            removed += 1
        conn.execute(
            'UPDATE space_merge_runs SET status = ?, reverted_at = ? WHERE id = ?',
            (MERGE_RUN_STATUS_REVERTED, _now(), run_id),
        )
        conn.commit()
    return {
        'id': run_id,
        'status': MERGE_RUN_STATUS_REVERTED,
        'removed': removed,
        'conflicts': len(conflicts),
        'conflict_ids': conflicts,
    }
