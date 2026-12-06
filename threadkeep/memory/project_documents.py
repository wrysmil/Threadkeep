"""项目 Markdown 文档领域服务。"""

from __future__ import annotations

import base64
import binascii
import json
import re
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Generator, cast

from loguru import logger

from threadkeep.memory.project_document_store import (
    ProjectDocumentStore,
    body_metadata,
    request_hash,
    utc_now,
)

MAX_DOCUMENT_BYTES = 256 * 1024
ACTIVE_LIMIT_BYTES = 10 * 1024 * 1024
ACTIVE_COUNT_LIMIT = 500
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


class ProjectDocumentError(ValueError):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class ProjectDocumentService:
    def __init__(
        self, workspace_path: Path, project_scopes: Callable[[], list[dict[str, str]]]
    ) -> None:
        self.workspace_path = Path(workspace_path)
        self.project_scopes = project_scopes
        self.store = ProjectDocumentStore(self.workspace_path / "memory" / "project-documents")

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        try:
            with self.store.connect() as conn:
                yield conn
        except sqlite3.Error as error:
            if getattr(error, "sqlite_errorcode", 0) & 0xFF in {
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            }:
                raise ProjectDocumentError("STORE_BUSY", "文档存储忙，请稍后重试") from error
            raise ProjectDocumentError("STORAGE_UNAVAILABLE", "文档存储不可用") from error

    def _workspace(self, workspace_id: str) -> None:
        if not workspace_id.strip() or workspace_id == "default":
            raise ProjectDocumentError("PROJECT_REQUIRED", "项目文档需要已选择的项目")
        try:
            known = {item["id"] for item in self.project_scopes()}
        except Exception:
            known: set[str] = set()
        if workspace_id not in known:
            raise ProjectDocumentError("PROJECT_REQUIRED", "项目未登记或已移除")

    @staticmethod
    def _text(value: Any, field: str, max_length: int, required: bool = False) -> str:
        if not isinstance(value, str):
            raise ProjectDocumentError("INVALID_INPUT", f"{field} 必须是字符串")
        value = value.strip()
        if required and not value:
            raise ProjectDocumentError("INVALID_INPUT", f"{field} 不能为空")
        if len(value) > max_length:
            raise ProjectDocumentError("INVALID_INPUT", f"{field} 过长")
        if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise ProjectDocumentError("INVALID_INPUT", f"{field} 必须是有效 UTF-8 文本")
        return value

    @staticmethod
    def _content(value: Any) -> bytes:
        if not isinstance(value, str) or "\x00" in value:
            raise ProjectDocumentError("INVALID_INPUT", "content 必须是有效 Markdown 文本")
        value = value.replace("\r\n", "\n").replace("\r", "\n")
        if not value.strip() or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise ProjectDocumentError("INVALID_INPUT", "content 不能为空且必须是有效 UTF-8 文本")
        try:
            encoded = value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ProjectDocumentError("INVALID_INPUT", "content 必须是有效 UTF-8 文本") from exc
        if len(encoded) > MAX_DOCUMENT_BYTES:
            raise ProjectDocumentError("DOCUMENT_TOO_LARGE", "文档超过单篇 256 KiB 上限")
        return encoded

    @staticmethod
    def _source_paths(value: Any) -> list[str]:
        if not isinstance(value, list):
            raise ProjectDocumentError("INVALID_INPUT", "sourcePaths 必须是不超过 20 项的数组")
        values = cast(list[Any], value)
        if len(values) > 20:
            raise ProjectDocumentError("INVALID_INPUT", "sourcePaths 必须是不超过 20 项的数组")
        paths: list[str] = []
        for path in values:
            if not isinstance(path, str) or not path or len(path) > 240:
                raise ProjectDocumentError("INVALID_INPUT", "sourcePaths 中的路径无效")
            if any(unicodedata.category(char) in {"Cc", "Cs"} for char in path):
                raise ProjectDocumentError("INVALID_INPUT", "sourcePaths 中的路径包含控制字符")
            path = path.strip()
            if not path:
                raise ProjectDocumentError("INVALID_INPUT", "sourcePaths 中的路径无效")
            if path.startswith(("/", "\\")) or _WINDOWS_DRIVE.match(path):
                raise ProjectDocumentError("INVALID_INPUT", "sourcePaths 必须是工作区相对路径")
            if ".." in path.replace("\\", "/").split("/"):
                raise ProjectDocumentError("INVALID_INPUT", "sourcePaths 不得包含 .. 路径段")
            if path not in paths:
                paths.append(path)
        return paths

    @staticmethod
    def _summary(row: sqlite3.Row) -> dict[str, Any]:
        body_key = str(row["body_key"])
        if re.fullmatch(r"[0-9a-f]{32}\.md", body_key) is None:
            raise ProjectDocumentError("DOCUMENT_INTEGRITY_ERROR", "文档正文引用无效", {"id": row["id"]})
        source_paths = cast(list[str], json.loads(str(row["source_paths"]))) if row["source_paths"] else []
        return {
            "id": row["id"],
            "workspaceId": row["workspace_id"],
            "title": row["title"],
            "description": row["description"],
            "status": row["status"],
            "revision": row["revision"],
            "contentHash": row["content_hash"],
            "sizeBytes": row["size_bytes"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "archivedAt": row["archived_at"],
            "storageRef": f"bodies/{body_key}",
            "sourcePaths": source_paths,
        }

    @staticmethod
    def _usage(conn: sqlite3.Connection, workspace_id: str) -> dict[str, int]:
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN status = 'active' THEN size_bytes ELSE 0 END), 0), "
            "COUNT(CASE WHEN status = 'active' THEN 1 END), "
            "COUNT(CASE WHEN status = 'archived' THEN 1 END) "
            "FROM project_documents WHERE workspace_id = ?",
            (workspace_id,),
        ).fetchone()
        return {
            "activeBytes": int(row[0]),
            "activeLimitBytes": ACTIVE_LIMIT_BYTES,
            "activeCount": int(row[1]),
            "archivedCount": int(row[2]),
            "activeCountLimit": ACTIVE_COUNT_LIMIT,
            "maxDocumentBytes": MAX_DOCUMENT_BYTES,
        }

    def _maintain_capacity(
        self,
        conn: sqlite3.Connection,
        *,
        workspace_id: str,
        size: int,
        now: str,
        current: sqlite3.Row | None,
        auto_archive: bool,
    ) -> list[str]:
        usage = self._usage(conn, workspace_id)
        projected_bytes = usage["activeBytes"] + size
        projected_count = usage["activeCount"] + (1 if current is None else 0)
        current_id = None
        if current is not None:
            projected_bytes -= int(current["size_bytes"])
            current_id = str(current["id"])
        if projected_bytes <= ACTIVE_LIMIT_BYTES and projected_count <= ACTIVE_COUNT_LIMIT:
            return []

        error = ProjectDocumentError("ACTIVE_CAPACITY_EXCEEDED", "项目活跃文档容量不足")
        if not auto_archive or size > ACTIVE_LIMIT_BYTES or ACTIVE_COUNT_LIMIT < 1:
            raise error
        candidates = conn.execute(
            "SELECT id, size_bytes FROM project_documents "
            "WHERE workspace_id = ? AND status = 'active' AND id IS NOT ? "
            "ORDER BY COALESCE(last_accessed_at, updated_at), updated_at, id",
            (workspace_id, current_id),
        )
        archived_ids: list[str] = []
        for row in candidates:
            archived_ids.append(str(row["id"]))
            projected_bytes -= int(row["size_bytes"])
            projected_count -= 1
            if projected_bytes <= ACTIVE_LIMIT_BYTES and projected_count <= ACTIVE_COUNT_LIMIT:
                break
        else:
            raise error

        conn.executemany(
            "UPDATE project_documents SET status = 'archived', archived_at = ?, "
            "updated_at = ?, revision = revision + 1 WHERE workspace_id = ? AND id = ?",
            ((now, now, workspace_id, doc_id) for doc_id in archived_ids),
        )
        return archived_ids

    def _record_access(self, workspace_id: str, ids: list[str], accessed_at: str) -> None:
        if not ids:
            return
        try:
            with self.store.connect(timeout=0.1) as conn:
                conn.executemany(
                    "UPDATE project_documents SET last_accessed_at = "
                    "MAX(COALESCE(last_accessed_at, updated_at), ?) "
                    "WHERE workspace_id = ? AND id = ? AND status = 'active'",
                    ((accessed_at, workspace_id, doc_id) for doc_id in ids),
                )
        except sqlite3.Error as error:
            # A busy or read-only store can still serve a verified document.
            logger.debug("project documents: access time not recorded ({})", type(error).__name__)

    def _read_verified(self, row: sqlite3.Row) -> str:
        try:
            content = self.store.read_body(row["body_key"], max_bytes=MAX_DOCUMENT_BYTES)
        except (OSError, ValueError) as exc:
            raise ProjectDocumentError(
                "DOCUMENT_INTEGRITY_ERROR", "文档正文不可读", {"id": row["id"]}
            ) from exc
        digest, size = body_metadata(content)
        if digest != row["content_hash"] or size != row["size_bytes"]:
            raise ProjectDocumentError(
                "DOCUMENT_INTEGRITY_ERROR", "文档正文完整性校验失败", {"id": row["id"]}
            )
        try:
            return content.decode("utf-8")
        except UnicodeError as exc:
            raise ProjectDocumentError(
                "DOCUMENT_INTEGRITY_ERROR", "文档正文编码无效", {"id": row["id"]}
            ) from exc

    def _request_replay(
        self, conn: sqlite3.Connection, workspace_id: str, request_id: str, digest: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT request_hash, response_json FROM project_document_requests WHERE workspace_id = ? AND request_id = ?",
            (workspace_id, request_id),
        ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != digest:
            raise ProjectDocumentError("REQUEST_ID_CONFLICT", "requestId 已用于另一份请求")
        return json.loads(row["response_json"])

    @staticmethod
    def _uuid(value: Any, field: str) -> str:
        if not isinstance(value, str):
            raise ProjectDocumentError("INVALID_INPUT", f"{field} 必须是 UUID")
        try:
            return str(uuid.UUID(value))
        except ValueError as exc:
            raise ProjectDocumentError("INVALID_INPUT", f"{field} 必须是 UUID") from exc

    @staticmethod
    def _revision(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ProjectDocumentError("INVALID_INPUT", "expectedRevision 必须是正整数")
        return value

    def _normalize_write_payload(self, mode: str, payload: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(payload)
        if mode == "create":
            normalized["title"] = self._text(payload.get("title"), "title", 120, True)
            normalized["description"] = self._text(
                payload.get("description", ""), "description", 500
            )
            normalized["content"] = self._content(payload.get("content")).decode("utf-8")
            paths = self._source_paths(normalized.pop("sourcePaths", []))
            if paths:
                normalized["source_paths"] = paths
        else:
            normalized["id"] = self._uuid(payload.get("id"), "id")
            normalized["expectedRevision"] = self._revision(payload.get("expectedRevision"))
            if mode == "update":
                if not any(
                    key in payload for key in ("title", "description", "content", "source_paths")
                ):
                    raise ProjectDocumentError("INVALID_INPUT", "更新至少提供一个字段")
                if "title" in payload:
                    normalized["title"] = self._text(payload["title"], "title", 120, True)
                if "description" in payload:
                    normalized["description"] = self._text(
                        payload["description"], "description", 500
                    )
                if "content" in payload:
                    normalized["content"] = self._content(payload["content"]).decode("utf-8")
                if "source_paths" in payload:
                    normalized["source_paths"] = self._source_paths(payload["source_paths"])
        return normalized

    def _save_request(
        self,
        conn: sqlite3.Connection,
        workspace_id: str,
        request_id: str,
        digest: str,
        response: dict[str, Any],
    ) -> None:
        conn.execute(
            "INSERT INTO project_document_requests(workspace_id, request_id, request_hash, response_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (workspace_id, request_id, digest, json.dumps(response, ensure_ascii=False), utc_now()),
        )

    @staticmethod
    def _bump_scope(conn: sqlite3.Connection, workspace_id: str) -> None:
        conn.execute(
            "INSERT INTO project_document_scopes(workspace_id, list_revision) VALUES (?, 1) "
            "ON CONFLICT(workspace_id) DO UPDATE SET list_revision = list_revision + 1",
            (workspace_id,),
        )

    @staticmethod
    def _prune_requests(conn: sqlite3.Connection) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        conn.execute("DELETE FROM project_document_requests WHERE created_at < ?", (cutoff,))

    def _write_body(self, content: bytes) -> str:
        try:
            return self.store.write_body(content)
        except OSError as exc:
            raise ProjectDocumentError("STORAGE_UNAVAILABLE", "文档正文写入失败") from exc

    def list(
        self,
        *,
        workspace_id: str,
        status: str = "active",
        query: str = "",
        cursor: str | None = None,
    ) -> dict[str, Any]:
        self._workspace(workspace_id)
        if status not in {"active", "archived"}:
            raise ProjectDocumentError("INVALID_INPUT", "status 无效")
        query_norm = unicodedata.normalize("NFKC", query or "").casefold().strip()
        if len(query_norm) > 200:
            raise ProjectDocumentError("INVALID_INPUT", "query 过长")
        cursor_revision: int | None = None
        cursor_key: tuple[str, str] | None = None
        if cursor:
            if len(cursor) > 1600:
                raise ProjectDocumentError("INVALID_INPUT", "cursor 过长")
            try:
                decoded_raw = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
                if not isinstance(decoded_raw, list):
                    raise ValueError
                decoded = cast(list[Any], decoded_raw)
                if len(decoded) != 5:
                    raise ValueError
                if decoded[:3] != [workspace_id, status, query_norm] or type(decoded[3]) is not int:
                    raise ValueError
                cursor_revision = decoded[3]
                if not isinstance(decoded[4], list):
                    raise ValueError
                key_values = cast(list[Any], decoded[4])
                if len(key_values) != 2 or not all(isinstance(item, str) for item in key_values):
                    raise ValueError
                cursor_key = (cast(str, key_values[0]), cast(str, key_values[1]))
            except (ValueError, TypeError, IndexError, json.JSONDecodeError, binascii.Error):
                raise ProjectDocumentError("INVALID_INPUT", "cursor 无效")
        with self._connect() as conn:
            conn.execute("BEGIN")
            scope_row = conn.execute(
                "SELECT list_revision FROM project_document_scopes WHERE workspace_id = ?",
                (workspace_id,),
            ).fetchone()
            current_revision = int(scope_row[0]) if scope_row is not None else 0
            if cursor and cursor_revision != current_revision:
                raise ProjectDocumentError("CURSOR_STALE", "文档列表已变化，请重新加载")
            statement = "SELECT * FROM project_documents WHERE workspace_id = ? AND status = ?"
            params: list[str] = [workspace_id, status]
            if cursor_key is not None:
                statement += " AND (updated_at, id) < (?, ?)"
                params.extend(cursor_key)
            statement += " ORDER BY updated_at DESC, id DESC"
            if not query_norm:
                statement += " LIMIT 31"
            page: list[sqlite3.Row] = []
            for row in conn.execute(statement, params):
                metadata = f"{row['title']} {row['description']}"
                if (
                    query_norm
                    and query_norm not in unicodedata.normalize("NFKC", metadata).casefold()
                ):
                    continue
                page.append(row)
                if len(page) == 31:
                    break
            next_cursor = None
            if len(page) == 31:
                page.pop()
                last = page[-1]
                next_cursor = base64.urlsafe_b64encode(
                    json.dumps(
                        [
                            workspace_id,
                            status,
                            query_norm,
                            current_revision,
                            [last["updated_at"], last["id"]],
                        ],
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ).encode()
                ).decode()
            return {
                "items": [self._summary(row) for row in page],
                "nextCursor": next_cursor,
                "usage": self._usage(conn, workspace_id),
            }

    def detail(self, *, workspace_id: str, id: str) -> dict[str, Any]:
        self._workspace(workspace_id)
        id = self._uuid(id, "id")
        with self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT * FROM project_documents WHERE workspace_id = ? AND id = ?",
                (workspace_id, id),
            ).fetchone()
            if row is None:
                raise ProjectDocumentError("DOCUMENT_NOT_FOUND", "文档不存在")
            result = {"document": {**self._summary(row), "content": self._read_verified(row)}}
            accessed_at = utc_now()
        if row["status"] == "active":
            self._record_access(workspace_id, [id], accessed_at)
        return result

    def _write(
        self, *, workspace_id: str, request_id: str, payload: dict[str, Any],
        mode: str, auto_archive: bool = False,
    ) -> dict[str, Any]:
        self._workspace(workspace_id)
        request_id = self._uuid(request_id, "requestId")
        payload = self._normalize_write_payload(mode, payload)
        digest_payload: dict[str, object] = {"action": mode, **payload}
        if auto_archive:
            digest_payload["auto_archive"] = True
        digest = request_hash(digest_payload)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._prune_requests(conn)
            replay = self._request_replay(conn, workspace_id, request_id, digest)
            if replay is not None:
                return replay
            now = utc_now()
            archived_ids: list[str] = []
            current: sqlite3.Row | None = None
            if mode != "create":
                current = conn.execute(
                    "SELECT * FROM project_documents WHERE workspace_id = ? AND id = ?",
                    (workspace_id, payload["id"]),
                ).fetchone()
                if current is None:
                    raise ProjectDocumentError("DOCUMENT_NOT_FOUND", "文档不存在")
                assert current is not None
                if current["revision"] != payload["expectedRevision"]:
                    raise ProjectDocumentError("REVISION_CONFLICT", "文档已被其他操作修改")
                if mode == "archive" and current["status"] == "archived":
                    raise ProjectDocumentError("DOCUMENT_ARCHIVED", "文档已经归档")
                if mode == "update" and current["status"] == "archived":
                    raise ProjectDocumentError("DOCUMENT_ARCHIVED", "归档文档不可编辑")
            content_bytes = (
                cast(str, payload["content"]).encode("utf-8") if "content" in payload else None
            )
            if mode == "create":
                title = cast(str, payload["title"])
                description = cast(str, payload["description"])
                assert content_bytes is not None
                digest_content, size = body_metadata(content_bytes)
                duplicate = conn.execute(
                    "SELECT * FROM project_documents WHERE workspace_id = ? AND content_hash = ?",
                    (workspace_id, digest_content),
                ).fetchone()
                if duplicate is not None:
                    raise ProjectDocumentError(
                        "DOCUMENT_DUPLICATE",
                        "同项目已有相同正文",
                        {"id": duplicate["id"], "status": duplicate["status"]},
                    )
                archived_ids = self._maintain_capacity(
                    conn, workspace_id=workspace_id, size=size, now=now,
                    current=None, auto_archive=auto_archive,
                )
                body_key = self._write_body(content_bytes)
                doc_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO project_documents (id, workspace_id, title, description, body_key, content_hash, size_bytes, revision, status, created_at, updated_at, archived_at, source_paths) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, NULL, ?)",
                    (
                        doc_id,
                        workspace_id,
                        title,
                        description,
                        body_key,
                        digest_content,
                        size,
                        1,
                        now,
                        now,
                        json.dumps(payload.get("source_paths", []), ensure_ascii=False),
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM project_documents WHERE id = ?", (doc_id,)
                ).fetchone()
                outcome = "created"
            elif mode == "archive":
                assert current is not None
                current_id = cast(str, current["id"])
                conn.execute(
                    "UPDATE project_documents SET status = 'archived', archived_at = ?, updated_at = ?, revision = revision + 1 WHERE id = ?",
                    (now, now, current_id),
                )
                row = conn.execute(
                    "SELECT * FROM project_documents WHERE id = ?", (current_id,)
                ).fetchone()
                outcome = "archived"
            elif mode == "delete":
                assert current is not None
                conn.execute(
                    "DELETE FROM project_documents WHERE workspace_id = ? AND id = ?",
                    (workspace_id, current["id"]),
                )
                row, outcome = current, "deleted"
            else:
                assert current is not None
                title = cast(str, payload.get("title", cast(str, current["title"])))
                description = cast(
                    str, payload.get("description", cast(str, current["description"]))
                )
                body_key = cast(str, current["body_key"])
                digest_content = cast(str, current["content_hash"])
                size = int(current["size_bytes"])
                source_paths = cast(list[str], json.loads(str(current["source_paths"]))) if current["source_paths"] else []
                if "source_paths" in payload:
                    source_paths = cast(list[str], payload["source_paths"])
                if content_bytes is not None:
                    digest_content, size = body_metadata(content_bytes)
                    duplicate = conn.execute(
                        "SELECT id, status FROM project_documents WHERE workspace_id = ? AND content_hash = ? AND id != ?",
                        (workspace_id, digest_content, current["id"]),
                    ).fetchone()
                    if duplicate is not None:
                        raise ProjectDocumentError(
                            "DOCUMENT_DUPLICATE",
                            "同项目已有相同正文",
                            {"id": duplicate["id"], "status": duplicate["status"]},
                        )
                    archived_ids = self._maintain_capacity(
                        conn, workspace_id=workspace_id, size=size, now=now,
                        current=current, auto_archive=auto_archive,
                    )
                    if digest_content != current["content_hash"]:
                        body_key = self._write_body(content_bytes)
                if (
                    title == current["title"]
                    and description == current["description"]
                    and digest_content == current["content_hash"]
                    and source_paths == json.loads(str(current["source_paths"]))
                ):
                    row, outcome = current, "unchanged"
                else:
                    conn.execute(
                        "UPDATE project_documents SET title = ?, description = ?, body_key = ?, "
                        "content_hash = ?, size_bytes = ?, source_paths = ?, revision = revision + 1, "
                        "updated_at = ?, last_accessed_at = ? WHERE id = ?",
                        (title, description, body_key, digest_content, size, json.dumps(source_paths, ensure_ascii=False), now, now, current["id"]),
                    )
                    row, outcome = (
                        conn.execute(
                            "SELECT * FROM project_documents WHERE id = ?", (current["id"],)
                        ).fetchone(),
                        "updated",
                    )
            if outcome != "unchanged" or archived_ids:
                self._bump_scope(conn, workspace_id)
            result: dict[str, Any] = {"outcome": outcome, "usage": self._usage(conn, workspace_id)}
            if outcome == "deleted":
                result["id"] = row["id"]
            else:
                result["document"] = self._summary(row)
            if archived_ids:
                result["maintenance"] = {"archivedDocumentIds": archived_ids}
            self._save_request(conn, workspace_id, request_id, digest, result)
        self.store.cleanup_orphans()
        return result

    def create(
        self, *, workspace_id: str, request_id: str, title: str, content: str,
        description: str = "", source_paths: list[str] | None = None,
        auto_archive: bool = False,
    ) -> dict[str, Any]:
        return self._write(
            workspace_id=workspace_id,
            request_id=request_id,
            payload={"title": title, "description": description, "content": content, "sourcePaths": [] if source_paths is None else source_paths},
            mode="create",
            auto_archive=auto_archive,
        )

    def update(
        self, *, workspace_id: str, id: str, request_id: str,
        expected_revision: int, auto_archive: bool = False, **fields: Any,
    ) -> dict[str, Any]:
        payload = {"id": id, "expectedRevision": expected_revision, **fields}
        return self._write(
            workspace_id=workspace_id, request_id=request_id, payload=payload, mode="update",
            auto_archive=auto_archive,
        )

    def archive(
        self, *, workspace_id: str, id: str, request_id: str, expected_revision: int
    ) -> dict[str, Any]:
        return self._write(
            workspace_id=workspace_id,
            request_id=request_id,
            payload={"id": id, "expectedRevision": expected_revision},
            mode="archive",
        )

    def delete(
        self,
        *,
        workspace_id: str,
        id: str,
        request_id: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        """Delete an active or archived document using the same version contract."""
        return self._write(
            workspace_id=workspace_id,
            request_id=request_id,
            payload={"id": id, "expectedRevision": expected_revision},
            mode="delete",
        )

    def search(
        self,
        *,
        workspace_id: str,
        query: str,
        limit: int = 4,
        include_archived: bool = False,
        id: str | None = None,
        record_access: bool = True,
    ) -> dict[str, Any]:
        self._workspace(workspace_id)
        query_norm = unicodedata.normalize("NFKC", query or "").casefold().strip()
        terms = query_norm.split()
        if not query_norm or len(query_norm) > 200 or len(terms) > 8 or not 1 <= limit <= 4:
            raise ProjectDocumentError("INVALID_INPUT", "query 和 limit 无效")
        if id:
            id = self._uuid(id, "id")
        with self._connect() as conn:
            conn.execute("BEGIN")
            clauses = ["workspace_id = ?"]
            params: list[Any] = [workspace_id]
            if id:
                clauses.append("id = ?")
                params.append(id)
            if not include_archived:
                clauses.append("status = 'active'")
            rows = conn.execute(
                f"SELECT * FROM project_documents WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, id DESC",
                params,
            ).fetchall()
            if id and not rows:
                exists = conn.execute(
                    "SELECT 1 FROM project_documents WHERE workspace_id = ? AND id = ?",
                    (workspace_id, id),
                ).fetchone()
                if exists is None:
                    raise ProjectDocumentError("DOCUMENT_NOT_FOUND", "文档不存在")
            candidates: list[tuple[int, str, sqlite3.Row, str, int, int]] = []
            for row in rows:
                content = self._read_verified(row)
                title = str(row["title"])
                normalized_title = unicodedata.normalize("NFKC", title).casefold()
                best_score = 0
                score = 0
                best_line: tuple[int, str, str] | None = None
                for index, line in enumerate(content.split("\n")):
                    normalized = unicodedata.normalize("NFKC", line).casefold()
                    if normalized.lstrip("#").strip() == normalized_title:
                        continue
                    counts = [normalized.count(term) for term in terms]
                    if 0 in counts:
                        continue
                    line_score = sum(counts)
                    score += line_score
                    if line_score > best_score:
                        best_score = line_score
                        best_line = (index, line, normalized)
                if best_line is None:
                    if all(term in normalized_title for term in terms):
                        score = sum(normalized_title.count(term) for term in terms)
                        preview, preview_start, preview_end = title, 0, 0
                        lines = content.split("\n")
                        for preview_index, preview_line in enumerate(lines):
                            candidate_preview = preview_line.strip()
                            if (
                                not candidate_preview
                                or candidate_preview.lstrip("#").strip().casefold() == title.casefold()
                            ):
                                continue
                            remaining = "\n".join(lines[preview_index:]).strip()
                            preview = remaining if len(remaining) <= 240 else remaining[:239].rstrip() + "…"
                            preview_start = preview_index
                            preview_end = preview_start + preview.count("\n")
                            break
                        candidates.append((
                            score,
                            str(row["updated_at"]),
                            row,
                            preview,
                            preview_start,
                            preview_end,
                        ))
                    continue
                index, line, normalized_line = best_line
                normalized_position = min(normalized_line.index(term) for term in terms)
                original_position = self._original_position(line, normalized_position)
                snippet = self._snippet(line, original_position)
                candidates.append((score, str(row["updated_at"]), row, snippet, index, index))
            candidates.sort(key=lambda item: str(item[2]["id"]), reverse=True)
            candidates.sort(key=lambda item: item[1], reverse=True)
            candidates.sort(key=lambda item: item[0], reverse=True)
            items = [
                {
                    "id": row["id"],
                    "title": row["title"],
                    "revision": row["revision"],
                    "status": row["status"],
                    "snippet": snippet,
                    "startLine": index + 1,
                    "endLine": end_index + 1,
                }
                for _, _, row, snippet, index, end_index in candidates[:limit]
            ]
            accessed_at = utc_now()
        if record_access:
            self._record_access(
                workspace_id,
                [str(item["id"]) for item in items if item["status"] == "active"],
                accessed_at,
            )
        return {"items": items}

    @staticmethod
    def _original_position(line: str, normalized_position: int) -> int:
        start, end = 0, len(line)
        while start < end:
            middle = (start + end) // 2
            prefix_length = len(unicodedata.normalize("NFKC", line[: middle + 1]).casefold())
            if prefix_length <= normalized_position:
                start = middle + 1
            else:
                end = middle
        return start

    @staticmethod
    def _snippet(line: str, position: int) -> str:
        limit = 240
        if len(line) <= limit:
            return line
        if position < limit // 2:
            return line[: limit - 1] + "…"
        if position >= len(line) - limit // 2:
            return "…" + line[-(limit - 1) :]
        start = position - limit // 2 + 1
        return "…" + line[start : start + limit - 2] + "…"


__all__ = ["ProjectDocumentError", "ProjectDocumentService"]
