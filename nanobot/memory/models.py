"""三层记忆系统的 dataclass 数据模型。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal


class MemoryType(str, Enum):
    FACT = 'fact'
    PREFERENCE = 'preference'
    SKILL = 'skill'
    ERROR = 'error'
    RULE = 'rule'
    EXPERIENCE = 'experience'


class MemoryPriority(str, Enum):
    SHORT_TERM = 'short_term'
    LONG_TERM = 'long_term'


class EpisodeOutcome(str, Enum):
    COMPLETED = 'completed'
    FAILED = 'failed'
    PARTIAL = 'partial'
    ONGOING = 'ongoing'


class EpisodeSource(str, Enum):
    MANUAL = 'manual'
    SESSION_END = 'session_end'
    CONTEXT_COMPRESS = 'context_compress'
    TOPIC_CHANGE = 'topic_change'
    DAILY_CONSOLIDATION = 'daily_consolidation'
    DELETION = 'deletion'
    IDLE = 'idle'


def _default_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Memory:
    id: str
    content: str
    created_at: str
    updated_at: str = field(default_factory=_default_now)
    type: MemoryType = MemoryType.FACT
    priority: MemoryPriority = MemoryPriority.LONG_TERM
    source: str = 'manual'
    importance_score: float = 0.5
    access_count: int = 0
    tags: list[str] = field(default_factory=list)
    subject: str = ''
    predicate: str = ''
    confidence: float = 0.5
    decay_rate: float = 0.1
    expires_at: str | None = None
    last_accessed_at: str | None = None
    superseded_by: str | None = None
    source_episode_id: str | None = None
    scope: str = 'global'
    scope_owner: str = ''
    agent_id: str = ''
    user_id: str = 'default'
    workspace_id: str = 'default'
    space_id: str = ''
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        """序列化为 SQLite 行 dict（JSON 字段已转字符串）。"""
        d = {
            'id': self.id,
            'content': self.content,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'type': self.type.value,
            'priority': self.priority.value,
            'source': self.source,
            'importance_score': self.importance_score,
            'access_count': self.access_count,
            'tags': json.dumps(self.tags, ensure_ascii=False),
            'subject': self.subject,
            'predicate': self.predicate,
            'confidence': self.confidence,
            'decay_rate': self.decay_rate,
            'expires_at': self.expires_at,
            'last_accessed_at': self.last_accessed_at,
            'superseded_by': self.superseded_by,
            'source_episode_id': self.source_episode_id,
            'scope': self.scope,
            'scope_owner': self.scope_owner,
            'agent_id': self.agent_id,
            'user_id': self.user_id,
            'workspace_id': self.workspace_id,
            'space_id': self.space_id,
            'metadata': json.dumps(self.metadata, ensure_ascii=False),
        }
        return d

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Memory":
        """从 ``to_row()`` 序列化得到的 dict 反构实例（旧 fallback 数据导入用）。"""
        return cls(
            id=row['id'],
            content=row['content'],
            created_at=row['created_at'],
            updated_at=row['updated_at'],
            type=MemoryType(row['type']) if not isinstance(row['type'], MemoryType) else row['type'],
            priority=MemoryPriority(row['priority']) if not isinstance(row['priority'], MemoryPriority) else row['priority'],
            source=row['source'],
            importance_score=row['importance_score'],
            access_count=row['access_count'],
            tags=json.loads(row['tags']) if isinstance(row['tags'], str) and row['tags'] else [],
            subject=row['subject'],
            predicate=row['predicate'],
            confidence=row['confidence'],
            decay_rate=row['decay_rate'],
            expires_at=row['expires_at'],
            last_accessed_at=row['last_accessed_at'],
            superseded_by=row['superseded_by'],
            source_episode_id=row['source_episode_id'],
            scope=row['scope'],
            scope_owner=row['scope_owner'],
            agent_id=row['agent_id'],
            user_id=row['user_id'],
            workspace_id=row['workspace_id'],
            space_id=row.get('space_id', '') or '',
            metadata=json.loads(row['metadata']) if isinstance(row['metadata'], str) and row['metadata'] else {},
        )



@dataclass
class MemorySpace:
    """工作区内的记忆空间容器。

    空间是**逻辑归属**而不是独立数据库：所有空间共用同一个 SQLite 库与向量
    索引，``Memory.space_id`` 指向所属空间。默认空间由工作区隐式创建。
    """

    id: str
    workspace_id: str = 'default'
    name: str = ''
    description: str = ''
    is_default: bool = False
    enabled: bool = True
    created_at: str = field(default_factory=_default_now)
    updated_at: str = field(default_factory=_default_now)

    def to_row(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'workspace_id': self.workspace_id,
            'name': self.name,
            'description': self.description,
            'is_default': 1 if self.is_default else 0,
            'enabled': 1 if self.enabled else 0,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }

    @classmethod
    def from_row(cls, row: Any) -> "MemorySpace":
        return cls(
            id=row['id'],
            workspace_id=row['workspace_id'],
            name=row['name'],
            description=row['description'],
            is_default=bool(row['is_default']),
            enabled=bool(row['enabled']),
            created_at=row['created_at'],
            updated_at=row['updated_at'],
        )


@dataclass
class Episode:
    id: str
    session_id: str
    summary: str
    started_at: str
    ended_at: str
    goal: str = ''
    outcome: EpisodeOutcome = EpisodeOutcome.COMPLETED
    source: EpisodeSource = EpisodeSource.SESSION_END
    action_nodes: list[dict[str, Any]] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    #: 与本情节关联的记忆：本批次产出的记忆 ∪ 按 subject↔entities 语义命中的记忆。
    linked_memory_ids: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    importance_score: float = 0.5
    access_count: int = 0
    compaction_checkpoint_id: str = ''
    workspace_snapshot_id: str = ''
    workspace_id: str = 'default'
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'session_id': self.session_id,
            'summary': self.summary,
            'goal': self.goal,
            'outcome': self.outcome.value,
            'source': self.source.value,
            'started_at': self.started_at,
            'ended_at': self.ended_at,
            'action_nodes': json.dumps(self.action_nodes, ensure_ascii=False),
            'entities': json.dumps(self.entities, ensure_ascii=False),
            'tools_used': json.dumps(self.tools_used, ensure_ascii=False),
            'linked_memory_ids': json.dumps(self.linked_memory_ids, ensure_ascii=False),
            'tags': json.dumps(self.tags, ensure_ascii=False),
            'importance_score': self.importance_score,
            'access_count': self.access_count,
            'compaction_checkpoint_id': self.compaction_checkpoint_id,
            'workspace_snapshot_id': self.workspace_snapshot_id,
            'workspace_id': self.workspace_id,
            'metadata': json.dumps(self.metadata, ensure_ascii=False),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Episode":
        """从 ``to_row()`` 序列化得到的 dict 反构实例（旧 fallback 数据导入用）。"""
        def _load_json_list(value: Any) -> list[Any]:
            if isinstance(value, str):
                return json.loads(value) if value else []
            if isinstance(value, list):
                return value
            return []

        return cls(
            id=row['id'],
            session_id=row['session_id'],
            summary=row['summary'],
            goal=row['goal'],
            outcome=EpisodeOutcome(row['outcome']) if not isinstance(row['outcome'], EpisodeOutcome) else row['outcome'],
            source=EpisodeSource(row['source']) if not isinstance(row['source'], EpisodeSource) else row['source'],
            started_at=row['started_at'],
            ended_at=row['ended_at'],
            action_nodes=_load_json_list(row['action_nodes']),
            entities=_load_json_list(row['entities']),
            tools_used=_load_json_list(row['tools_used']),
            linked_memory_ids=_load_json_list(row['linked_memory_ids']),
            tags=_load_json_list(row['tags']),
            importance_score=row['importance_score'],
            access_count=row['access_count'],
            compaction_checkpoint_id=row['compaction_checkpoint_id'],
            workspace_snapshot_id=row['workspace_snapshot_id'],
            workspace_id=row.get('workspace_id') or 'default',
            metadata=(
                json.loads(row['metadata']) if isinstance(row.get('metadata'), str) and row['metadata']
                else dict(row['metadata']) if isinstance(row.get('metadata'), dict)
                else {}
            ),
        )


@dataclass
class ScratchpadEntry:
    user_id: str
    workspace_id: str
    updated_at: str
    content: str = ''
    active_projects: list[str] = field(default_factory=list)
    current_focus: str = ''
    open_questions: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)

    def to_row(self) -> dict[str, Any]:
        return {
            'user_id': self.user_id,
            'workspace_id': self.workspace_id,
            'content': self.content,
            'active_projects': json.dumps(self.active_projects, ensure_ascii=False),
            'current_focus': self.current_focus,
            'open_questions': json.dumps(self.open_questions, ensure_ascii=False),
            'next_steps': json.dumps(self.next_steps, ensure_ascii=False),
            'updated_at': self.updated_at,
        }


@dataclass
class ExtractionState:
    """``session_extraction_state`` 表的行数据模型（WU-A idle 增量提取游标）。

    - ``last_count``: 本会话上次增量抽取覆盖到的 ``session.messages`` 长度；
      下次 ``extract_incremental(session, last_count)`` 只扫增量。
    - ``last_source``: 上次抽取的来源标签（``session_end`` / ``deletion`` /
      ``context_compress`` / ``idle`` / ``topic_change``）；保留用于审计与
      未来策略判定。
    - ``last_extracted_at``: 上次成功抽取的 ISO-8601 UTC 时间戳。
    - ``updated_at``: 本行任意字段最近一次写入时间（UPSERT 总会刷新）。

    记忆减法（契约 §2.3）：
    - ``generation``: 本行进度所属的持久记忆代；与请求代不同即视为无进度。
    - ``last_seq``: 该 generation 内已提交到的持久消息坐标（唯一进度指针）。
    - ``last_count`` 等旧字段只为兼容读取保留，不再作为第二条进度链。
    """

    session_key: str
    last_count: int
    last_source: str
    last_extracted_at: str
    updated_at: str
    generation: str = ""
    last_seq: int = 0


@dataclass(frozen=True)
class ExtractionRequest:
    """一次记忆提取请求的稳定消费边界（契约 §2）。

    ``(workspace_id, session_key, generation)`` 是消费键，``through_seq`` 是该
    请求要处理到的持久消息坐标上界；``reason`` 保留现有审计来源值，
    ``flush`` 表示调用方要求立即处理而非等待后台生命周期。
    """

    workspace_id: str
    session_key: str
    generation: str
    through_seq: int
    reason: str
    flush: bool = False


@dataclass(frozen=True)
class BatchReceipt:
    """一张 ``memory_extraction_batches`` 行的对外回执（契约 §2）。

    ``status`` 只取契约列出的四个值；失败时 ``error_code`` 给出结构化错误码，
    而不是把模型错误文本当作空成功。
    """

    batch_id: str
    status: Literal["pending", "partial", "failed", "completed"]
    through_seq: int
    memory_ids: tuple[str, ...] = ()
    episode_ids: tuple[str, ...] = ()
    error_code: str | None = None


@dataclass
class ProjectDocument:
    """``project_documents`` 表：带版本与归档的项目档案。"""

    id: str
    title: str
    summary: str = ''
    body: str = ''
    workspace_id: str = 'default'
    status: str = 'active'
    version: int = 1
    space_id: str = ''
    tags: list[str] = field(default_factory=list)
    source_session_id: str = ''
    source_turn_id: str = ''
    created_at: str = field(default_factory=_default_now)
    updated_at: str = field(default_factory=_default_now)
    archived_at: str = ''

    def to_row(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'workspace_id': self.workspace_id,
            'title': self.title,
            'summary': self.summary,
            'body': self.body,
            'status': self.status,
            'version': self.version,
            'space_id': self.space_id,
            'tags': json.dumps(self.tags, ensure_ascii=False),
            'source_session_id': self.source_session_id,
            'source_turn_id': self.source_turn_id,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'archived_at': self.archived_at,
        }

    @classmethod
    def from_row(cls, row: Any) -> 'ProjectDocument':
        return cls(
            id=row['id'],
            workspace_id=row['workspace_id'] or 'default',
            title=row['title'],
            summary=row['summary'] or '',
            body=row['body'] or '',
            status=row['status'] or 'active',
            version=int(row['version'] or 1),
            space_id=row['space_id'] or '',
            tags=(
                json.loads(row['tags'])
                if isinstance(row['tags'], str) and row['tags']
                else []
            ),
            source_session_id=row['source_session_id'] or '',
            source_turn_id=row['source_turn_id'] or '',
            created_at=row['created_at'],
            updated_at=row['updated_at'],
            archived_at=row['archived_at'] or '',
        )


@dataclass
class ProjectDocumentVersion:
    """``project_document_versions`` 表：档案每次写入的快照。"""

    id: str
    document_id: str
    version: int
    title: str = ''
    summary: str = ''
    body: str = ''
    author: str = 'manual'
    note: str = ''
    created_at: str = field(default_factory=_default_now)

    def to_row(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'document_id': self.document_id,
            'version': self.version,
            'title': self.title,
            'summary': self.summary,
            'body': self.body,
            'author': self.author,
            'note': self.note,
            'created_at': self.created_at,
        }

    @classmethod
    def from_row(cls, row: Any) -> 'ProjectDocumentVersion':
        return cls(
            id=row['id'],
            document_id=row['document_id'],
            version=int(row['version']),
            title=row['title'] or '',
            summary=row['summary'] or '',
            body=row['body'] or '',
            author=row['author'] or 'manual',
            note=row['note'] or '',
            created_at=row['created_at'],
        )


@dataclass
class ReviewSuggestion:
    """``review_suggestions`` 表：复盘产出的待审建议。"""

    id: str
    workspace_id: str = 'default'
    review_kind: str = 'memory'
    session_id: str = ''
    turn_id: str = ''
    target_kind: str = 'hot_memory'
    target_document_id: str = ''
    title: str = ''
    content: str = ''
    rationale: str = ''
    confidence: float = 0.5
    status: str = 'pending'
    dedupe_key: str = ''
    evidence: dict[str, Any] = field(default_factory=dict)
    source_turn_ids: list[str] = field(default_factory=list)
    model: str = ''
    created_at: str = field(default_factory=_default_now)
    reviewed_at: str = ''
    applied_memory_id: str = ''
    applied_document_id: str = ''

    def to_row(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'workspace_id': self.workspace_id,
            'review_kind': self.review_kind,
            'session_id': self.session_id,
            'turn_id': self.turn_id,
            'target_kind': self.target_kind,
            'target_document_id': self.target_document_id,
            'title': self.title,
            'content': self.content,
            'rationale': self.rationale,
            'confidence': self.confidence,
            'status': self.status,
            'dedupe_key': self.dedupe_key,
            'evidence': json.dumps(self.evidence, ensure_ascii=False),
            'source_turn_ids': json.dumps(self.source_turn_ids, ensure_ascii=False),
            'model': self.model,
            'created_at': self.created_at,
            'reviewed_at': self.reviewed_at,
            'applied_memory_id': self.applied_memory_id,
            'applied_document_id': self.applied_document_id,
        }

    @classmethod
    def from_row(cls, row: Any) -> 'ReviewSuggestion':
        return cls(
            id=row['id'],
            workspace_id=row['workspace_id'] or 'default',
            review_kind=row['review_kind'] or 'memory',
            session_id=row['session_id'] or '',
            turn_id=row['turn_id'] or '',
            target_kind=row['target_kind'] or 'hot_memory',
            target_document_id=row['target_document_id'] or '',
            title=row['title'] or '',
            content=row['content'] or '',
            rationale=row['rationale'] or '',
            confidence=float(row['confidence']),
            status=row['status'] or 'pending',
            dedupe_key=row['dedupe_key'] or '',
            evidence=(
                json.loads(row['evidence'])
                if isinstance(row['evidence'], str) and row['evidence']
                else {}
            ),
            source_turn_ids=(
                json.loads(row['source_turn_ids'])
                if isinstance(row['source_turn_ids'], str) and row['source_turn_ids']
                else []
            ),
            model=row['model'] or '',
            created_at=row['created_at'],
            reviewed_at=row['reviewed_at'] or '',
            applied_memory_id=row['applied_memory_id'] or '',
            applied_document_id=row['applied_document_id'] or '',
        )
