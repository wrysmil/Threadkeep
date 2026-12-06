"""项目档案：带版本与归档的 Markdown 文书。

档案正文独立于记忆条目管理：记忆空间只能通过 ID 引用档案，召回时拿到的是
``title`` + ``summary``，正文按需拉取。每次写入都留一版快照，归档/恢复同样
记一版，因此任何时刻都能看到「谁在什么理由下改了什么」。
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Sequence

from threadkeep.memory.models import ProjectDocument, ProjectDocumentVersion

logger = logging.getLogger(__name__)

STATUS_ACTIVE = 'active'
STATUS_ARCHIVED = 'archived'

MAX_TITLE_CHARS = 120
MAX_SUMMARY_CHARS = 400
MAX_BODY_CHARS = 200_000
MAX_TAGS = 20

_INSERT_SQL = """
INSERT INTO project_documents (
    id, workspace_id, title, summary, body, status, version, space_id, tags,
    source_session_id, source_turn_id, created_at, updated_at, archived_at
) VALUES (
    :id, :workspace_id, :title, :summary, :body, :status, :version, :space_id, :tags,
    :source_session_id, :source_turn_id, :created_at, :updated_at, :archived_at
)
"""

_UPDATE_SQL = """
UPDATE project_documents SET
    title = :title,
    summary = :summary,
    body = :body,
    status = :status,
    version = :version,
    space_id = :space_id,
    tags = :tags,
    updated_at = :updated_at,
    archived_at = :archived_at
WHERE id = :id
"""


def _now() -> str:
    from threadkeep.memory.models import _default_now

    return _default_now()


def _clean_tags(tags: Sequence[str] | None) -> list[str]:
    if not tags:
        return []
    seen: list[str] = []
    for tag in tags:
        value = str(tag).strip()
        if value and value not in seen:
            seen.append(value)
    return seen[:MAX_TAGS]


def create_document(
    conn: Any,
    *,
    workspace_id: str,
    title: str,
    body: str = '',
    summary: str = '',
    tags: Sequence[str] | None = None,
    space_id: str = '',
    source_session_id: str = '',
    source_turn_id: str = '',
    author: str = 'manual',
    note: str = '',
) -> ProjectDocument:
    """新建档案并写入第 1 版。"""
    clean_title = (title or '').strip()
    if not clean_title:
        raise ValueError('项目档案标题不能为空')
    if len(clean_title) > MAX_TITLE_CHARS:
        raise ValueError(f'项目档案标题不能超过 {MAX_TITLE_CHARS} 字')
    clean_body = body or ''
    if len(clean_body) > MAX_BODY_CHARS:
        raise ValueError(f'项目档案正文不能超过 {MAX_BODY_CHARS} 字')
    now = _now()
    document = ProjectDocument(
        id=f'doc-{uuid.uuid4().hex}',
        title=clean_title,
        summary=(summary or '').strip()[:MAX_SUMMARY_CHARS],
        body=clean_body,
        workspace_id=workspace_id or 'default',
        status=STATUS_ACTIVE,
        version=1,
        space_id=space_id or '',
        tags=_clean_tags(tags),
        source_session_id=source_session_id or '',
        source_turn_id=source_turn_id or '',
        created_at=now,
        updated_at=now,
    )
    conn.execute(_INSERT_SQL, document.to_row())
    _append_version(conn, document, author=author, note=note or '创建')
    return document


def _append_version(
    conn: Any, document: ProjectDocument, *, author: str, note: str
) -> ProjectDocumentVersion:
    version = ProjectDocumentVersion(
        id=f'docver-{uuid.uuid4().hex}',
        document_id=document.id,
        version=document.version,
        title=document.title,
        summary=document.summary,
        body=document.body,
        author=author or 'manual',
        note=note or '',
        created_at=document.updated_at,
    )
    conn.execute(
        """
        INSERT INTO project_document_versions (
            id, document_id, version, title, summary, body, author, note, created_at
        ) VALUES (
            :id, :document_id, :version, :title, :summary, :body, :author, :note, :created_at
        )
        """,
        version.to_row(),
    )
    return version


def get_document(conn: Any, document_id: str) -> ProjectDocument | None:
    row = conn.execute(
        'SELECT * FROM project_documents WHERE id = ?', (document_id,)
    ).fetchone()
    return ProjectDocument.from_row(row) if row else None


def list_documents(
    conn: Any,
    *,
    workspace_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[ProjectDocument]:
    clauses: list[str] = []
    params: list[Any] = []
    if workspace_id:
        clauses.append('workspace_id = ?')
        params.append(workspace_id)
    if status:
        clauses.append('status = ?')
        params.append(status)
    where = f'WHERE {" AND ".join(clauses)}' if clauses else ''
    params.extend([max(1, min(int(limit), 200)), max(0, int(offset))])
    rows = conn.execute(
        f'SELECT * FROM project_documents {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?',
        params,
    ).fetchall()
    return [ProjectDocument.from_row(row) for row in rows]


def search_documents(
    conn: Any,
    *,
    query: str,
    workspace_id: str | None = None,
    include_archived: bool = False,
    limit: int = 30,
) -> list[ProjectDocument]:
    """标题/摘要/正文的关键词检索（大小写不敏感的子串匹配）。"""
    term = (query or '').strip()
    if not term:
        return []
    like = f'%{term}%'
    clauses = ['(title LIKE ? OR summary LIKE ? OR body LIKE ?)']
    params: list[Any] = [like, like, like]
    if workspace_id:
        clauses.append('workspace_id = ?')
        params.append(workspace_id)
    if not include_archived:
        clauses.append("status = 'active'")
    params.append(max(1, min(int(limit), 200)))
    rows = conn.execute(
        f'SELECT * FROM project_documents WHERE {" AND ".join(clauses)} '
        'ORDER BY updated_at DESC LIMIT ?',
        params,
    ).fetchall()
    return [ProjectDocument.from_row(row) for row in rows]


def update_document(
    conn: Any,
    document_id: str,
    *,
    expected_version: int,
    title: str | None = None,
    body: str | None = None,
    summary: str | None = None,
    tags: Sequence[str] | None = None,
    space_id: str | None = None,
    author: str = 'manual',
    note: str = '',
) -> ProjectDocument:
    """按期望版本写入新版本；版本不匹配抛 ``ValueError``（乐观并发）。"""
    document = get_document(conn, document_id)
    if document is None:
        raise LookupError(f'项目档案不存在：{document_id}')
    if int(expected_version) != document.version:
        raise ValueError(
            f'项目档案版本已变化（期望 {expected_version}，实际 {document.version}）'
        )
    if document.status == STATUS_ARCHIVED:
        raise ValueError('已归档的项目档案需先恢复再编辑')
    next_title = document.title if title is None else (title or '').strip()
    if not next_title:
        raise ValueError('项目档案标题不能为空')
    if len(next_title) > MAX_TITLE_CHARS:
        raise ValueError(f'项目档案标题不能超过 {MAX_TITLE_CHARS} 字')
    next_body = document.body if body is None else body
    if len(next_body) > MAX_BODY_CHARS:
        raise ValueError(f'项目档案正文不能超过 {MAX_BODY_CHARS} 字')

    updated = ProjectDocument(
        id=document.id,
        workspace_id=document.workspace_id,
        title=next_title,
        summary=(
            document.summary if summary is None else (summary or '').strip()[:MAX_SUMMARY_CHARS]
        ),
        body=next_body,
        status=document.status,
        version=document.version + 1,
        space_id=document.space_id if space_id is None else space_id or '',
        tags=document.tags if tags is None else _clean_tags(tags),
        source_session_id=document.source_session_id,
        source_turn_id=document.source_turn_id,
        created_at=document.created_at,
        updated_at=_now(),
        archived_at=document.archived_at,
    )
    conn.execute(_UPDATE_SQL, updated.to_row())
    _append_version(conn, updated, author=author, note=note or '编辑')
    return updated


def archive_document(
    conn: Any, document_id: str, *, expected_version: int, author: str = 'manual', note: str = ''
) -> ProjectDocument:
    return _set_status(
        conn,
        document_id,
        expected_version=expected_version,
        status=STATUS_ARCHIVED,
        author=author,
        note=note or '归档',
    )


def restore_document(
    conn: Any, document_id: str, *, expected_version: int, author: str = 'manual', note: str = ''
) -> ProjectDocument:
    return _set_status(
        conn,
        document_id,
        expected_version=expected_version,
        status=STATUS_ACTIVE,
        author=author,
        note=note or '恢复',
    )


def _set_status(
    conn: Any,
    document_id: str,
    *,
    expected_version: int,
    status: str,
    author: str,
    note: str,
) -> ProjectDocument:
    document = get_document(conn, document_id)
    if document is None:
        raise LookupError(f'项目档案不存在：{document_id}')
    if int(expected_version) != document.version:
        raise ValueError(
            f'项目档案版本已变化（期望 {expected_version}，实际 {document.version}）'
        )
    now = _now()
    updated = ProjectDocument(
        id=document.id,
        workspace_id=document.workspace_id,
        title=document.title,
        summary=document.summary,
        body=document.body,
        status=status,
        version=document.version + 1,
        space_id=document.space_id,
        tags=document.tags,
        source_session_id=document.source_session_id,
        source_turn_id=document.source_turn_id,
        created_at=document.created_at,
        updated_at=now,
        archived_at=now if status == STATUS_ARCHIVED else '',
    )
    conn.execute(_UPDATE_SQL, updated.to_row())
    _append_version(conn, updated, author=author, note=note)
    return updated


def list_versions(
    conn: Any, document_id: str, *, limit: int = 50
) -> list[ProjectDocumentVersion]:
    rows = conn.execute(
        'SELECT * FROM project_document_versions WHERE document_id = ? '
        'ORDER BY version DESC LIMIT ?',
        (document_id, max(1, min(int(limit), 200))),
    ).fetchall()
    return [ProjectDocumentVersion.from_row(row) for row in rows]


def get_version(
    conn: Any, document_id: str, version: int
) -> ProjectDocumentVersion | None:
    row = conn.execute(
        'SELECT * FROM project_document_versions WHERE document_id = ? AND version = ?',
        (document_id, int(version)),
    ).fetchone()
    return ProjectDocumentVersion.from_row(row) if row else None


def markdown_export(document: ProjectDocument) -> str:
    """把档案导出成带标题与元信息的 Markdown。"""
    lines = [f'# {document.title}', '']
    if document.summary:
        lines.extend([f'> {document.summary}', ''])
    lines.append(document.body)
    lines.extend(
        [
            '',
            '---',
            f'- 档案：{document.id}',
            f'- 版本：v{document.version}',
            f'- 状态：{document.status}',
            f'- 更新时间：{document.updated_at}',
        ]
    )
    if document.tags:
        lines.append(f'- 标签：{"、".join(document.tags)}')
    return '\n'.join(lines)


def document_payload(document: ProjectDocument) -> dict[str, Any]:
    return {
        'id': document.id,
        'workspace_id': document.workspace_id,
        'title': document.title,
        'summary': document.summary,
        'body': document.body,
        'status': document.status,
        'version': document.version,
        'space_id': document.space_id,
        'tags': list(document.tags),
        'source_session_id': document.source_session_id,
        'source_turn_id': document.source_turn_id,
        'created_at': document.created_at,
        'updated_at': document.updated_at,
        'archived_at': document.archived_at,
    }


def version_payload(version: ProjectDocumentVersion) -> dict[str, Any]:
    return {
        'id': version.id,
        'document_id': version.document_id,
        'version': version.version,
        'title': version.title,
        'summary': version.summary,
        'body': version.body,
        'author': version.author,
        'note': version.note,
        'created_at': version.created_at,
    }


def dumps_evidence(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
