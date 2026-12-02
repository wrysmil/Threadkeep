"""Transport-neutral project-document WebUI operations."""

from __future__ import annotations

import sqlite3
from typing import Any

from nanobot.memory.project_documents import ProjectDocumentError, ProjectDocumentService
from nanobot.webui.settings_contracts import WebUISettingsError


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
    }.get(getattr(exc, "code", ""), 400)
    error = WebUISettingsError(str(exc), status=status)
    setattr(error, "code", getattr(exc, "code", "DOCUMENT_ERROR"))
    setattr(error, "details", getattr(exc, "details", None))
    return error


def _call(service: ProjectDocumentService, method: str, **kwargs: Any) -> dict[str, Any]:
    try:
        return getattr(service, method)(**kwargs)
    except ProjectDocumentError as exc:
        raise _service_error(exc) from exc
    except (OSError, sqlite3.Error) as exc:
        error = WebUISettingsError(
            "project document store is unavailable; retry in a moment",
            status=503,
        )
        setattr(error, "code", "STORAGE_UNAVAILABLE")
        setattr(error, "details", {})
        raise error from exc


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
) -> dict[str, Any]:
    return _call(
        service,
        "create",
        workspace_id=workspace_id,
        request_id=request_id,
        title=title,
        content=content,
        description=description,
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

