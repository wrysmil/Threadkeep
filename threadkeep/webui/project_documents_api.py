"""Transport-neutral project-document WebUI operations."""

from __future__ import annotations

import sqlite3
from typing import Any

from threadkeep.memory.project_documents import ProjectDocumentError, ProjectDocumentService
from threadkeep.webui.settings_contracts import WebUISettingsError


def _service_error(exc: ProjectDocumentError) -> WebUISettingsError:
    status = {
        "PROJECT_REQUIRED": 404,
        "DOCUMENT_NOT_FOUND": 404,
        "INVALID_INPUT": 400,
        "DOCUMENT_TOO_LARGE": 413,
        "REVISION_CONFLICT": 409,
        "DOCUMENT_ARCHIVED": 409,
        "DOCUMENT_DUPLICATE": 409,
        "ACTIVE_CAPACITY_EXCEEDED": 409,
        "REQUEST_ID_CONFLICT": 409,
        "CURSOR_STALE": 409,
        "DOCUMENT_INTEGRITY_ERROR": 503,
        "STORE_BUSY": 503,
        "STORAGE_UNAVAILABLE": 503,
    }.get(exc.code, 400)
    return WebUISettingsError(str(exc), status=status, code=exc.code, details=exc.details)


def _call(service: ProjectDocumentService, method: str, **kwargs: Any) -> dict[str, Any]:
    try:
        return getattr(service, method)(**kwargs)
    except ProjectDocumentError as exc:
        raise _service_error(exc) from exc
    except (OSError, sqlite3.Error) as exc:
        raise WebUISettingsError(
            "project document store is unavailable; retry in a moment",
            status=503,
            code="STORAGE_UNAVAILABLE",
        ) from exc


def list_project_documents(
    service: ProjectDocumentService,
    *,
    workspace_id: str,
    status: str = "active",
    query: str = "",
    cursor: str | None = None,
) -> dict[str, Any]:
    return _call(
        service,
        "list",
        workspace_id=workspace_id,
        status=status,
        query=query,
        cursor=cursor,
    )


def project_document_detail(
    service: ProjectDocumentService, *, workspace_id: str, id: str
) -> dict[str, Any]:
    return _call(service, "detail", workspace_id=workspace_id, id=id)


def create_project_document(
    service: ProjectDocumentService,
    *,
    workspace_id: str,
    request_id: str,
    title: str,
    content: str,
    description: str = "",
    source_paths: list[str] | None = None,
) -> dict[str, Any]:
    return _call(
        service,
        "create",
        workspace_id=workspace_id,
        request_id=request_id,
        title=title,
        content=content,
        description=description,
        source_paths=[] if source_paths is None else source_paths,
    )


def update_project_document(
    service: ProjectDocumentService,
    *,
    workspace_id: str,
    id: str,
    request_id: str,
    expected_revision: int,
    **patch: Any,
) -> dict[str, Any]:
    return _call(
        service,
        "update",
        workspace_id=workspace_id,
        id=id,
        request_id=request_id,
        expected_revision=expected_revision,
        **patch,
    )


def archive_project_document(
    service: ProjectDocumentService,
    *,
    workspace_id: str,
    id: str,
    request_id: str,
    expected_revision: int,
) -> dict[str, Any]:
    return _call(
        service,
        "archive",
        workspace_id=workspace_id,
        id=id,
        request_id=request_id,
        expected_revision=expected_revision,
    )


def delete_project_document(
    service: ProjectDocumentService,
    *,
    workspace_id: str,
    id: str,
    request_id: str,
    expected_revision: int,
) -> dict[str, Any]:
    return _call(
        service,
        "delete",
        workspace_id=workspace_id,
        id=id,
        request_id=request_id,
        expected_revision=expected_revision,
    )

