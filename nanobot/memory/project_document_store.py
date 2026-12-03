"""低层项目文档存储。

正文放在独立 Markdown 文件，SQLite 只保存索引和幂等写回执。上层服务负责
工作区和输入语义，存储层只处理原子文件写入与事务。
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import sqlite3
import stat
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator

from loguru import logger

_BODY_NAME = re.compile(r"[0-9a-f]{32}\.md")
_TEMP_NAME = re.compile(r"\.document-[0-9a-f]{32}\.tmp")

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS project_documents (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    body_key TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived_at TEXT,
    last_accessed_at TEXT,
    source_paths TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_project_documents_scope
    ON project_documents(workspace_id, status, updated_at DESC, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_project_documents_hash
    ON project_documents(workspace_id, content_hash);
CREATE TABLE IF NOT EXISTS project_document_scopes (
    workspace_id TEXT PRIMARY KEY,
    list_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS project_document_requests (
    workspace_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id, request_id)
);
CREATE INDEX IF NOT EXISTS idx_project_document_requests_created
    ON project_document_requests(created_at);
PRAGMA user_version = 3;
"""


class ProjectDocumentStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.body_dir = self.root / "bodies"
        self.db_path = self.root / "index.db"
        self.body_dir.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def connect(self, *, timeout: float = 15.0) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(self.db_path, timeout=timeout)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA synchronous = FULL")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = DELETE")
            conn.execute("BEGIN IMMEDIATE")
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version == 0:
                conn.executescript(SCHEMA)
            elif version in {1, 2}:
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(project_documents)")}
                if "source_paths" not in columns:
                    conn.execute("ALTER TABLE project_documents ADD COLUMN source_paths TEXT NOT NULL DEFAULT '[]'")
                if "last_accessed_at" not in columns:
                    conn.execute("ALTER TABLE project_documents ADD COLUMN last_accessed_at TEXT")
                conn.execute("PRAGMA user_version = 3")
            elif version != 3:
                raise sqlite3.DatabaseError("unsupported project document schema")
        self.cleanup_orphans()

    def cleanup_orphans(self) -> None:
        """Remove only application-owned, unreferenced body files under EXCLUSIVE lock."""
        try:
            with self.connect(timeout=0.1) as conn:
                conn.execute("BEGIN EXCLUSIVE")
                referenced = {
                    str(row[0])
                    for row in conn.execute("SELECT body_key FROM project_documents").fetchall()
                }
                for path in self.body_dir.iterdir():
                    if path.is_symlink() or not path.is_file():
                        continue
                    if path.name not in referenced and (
                        _BODY_NAME.fullmatch(path.name) or _TEMP_NAME.fullmatch(path.name)
                    ):
                        path.unlink(missing_ok=True)
        except (OSError, sqlite3.Error) as error:
            # Cleanup is maintenance. A busy or read-only directory must not
            # turn an already committed document mutation into a failed write.
            logger.debug("project documents: deferred body cleanup ({})", type(error).__name__)

    def write_body(self, content: bytes) -> str:
        key = uuid.uuid4().hex
        body_key = f"{key}.md"
        temporary = self.body_dir / f".document-{key}.tmp"
        fd = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self.body_dir / body_key)
            self._fsync_directory()
            return body_key
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def read_body(self, body_key: str, *, max_bytes: int = 256 * 1024) -> bytes:
        path = self.body_dir / body_key
        if not _BODY_NAME.fullmatch(body_key) or path.is_symlink():
            raise FileNotFoundError(body_key)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            status = os.fstat(handle.fileno())
            if not stat.S_ISREG(status.st_mode) or status.st_size > max_bytes:
                raise ValueError(body_key)
            content = handle.read(max_bytes + 1)
        if len(content) > max_bytes:
            raise ValueError(body_key)
        return content

    def _fsync_directory(self) -> None:
        if os.name == "nt":
            return
        fd = os.open(self.body_dir, os.O_RDONLY)
        try:
            try:
                os.fsync(fd)
            except OSError as error:
                if error.errno not in {errno.EINVAL, errno.ENOTSUP}:
                    raise
        finally:
            os.close(fd)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def body_metadata(content: bytes) -> tuple[str, int]:
    return hashlib.sha256(content).hexdigest(), len(content)


def request_hash(payload: dict[str, object]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
