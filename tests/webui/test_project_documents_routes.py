from __future__ import annotations

from typing import Any

from nanobot.webui.memory_routes import MemorySettingsHandler, MemorySettingsOperations
from nanobot.webui.settings_contracts import SettingsRequest
from nanobot.webui.settings_routes import _SETTINGS_MUTATION_PATHS, _SYSTEM_ROUTES
from nanobot.webui.ws_http import _WEBUI_MUTATION_PATHS


def _operation(**overrides: Any) -> MemorySettingsOperations:
    def ok(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "args": args, "kwargs": kwargs}

    values = {
        "list_memories": ok,
        "search_memories": ok,
        "fetch_memory": ok,
        "list_episodes": ok,
        "fetch_episode": ok,
        "fetch_scratchpad": ok,
        "fetch_stats": ok,
        "create_memory": ok,
        "update_memory": ok,
        "delete_memory": ok,
        "update_episode": ok,
        "delete_episode": ok,
        "save_scratchpad": ok,
        "reindex_vector": ok,
        "sync_vector": ok,
        "refresh_memory_md": ok,
        "get_memory_md_content": ok,
        **overrides,
    }
    return MemorySettingsOperations(**values)


def test_project_document_create_dispatches_explicit_payload() -> None:
    handler = MemorySettingsHandler(
        _operation(project_document_create=lambda **kwargs: {"received": kwargs})
    )
    result = handler.handle(
        "project-document-create",
        SettingsRequest(
            query={},
            payload={
                "workspaceId": "project-a",
                "requestId": "req-1",
                "title": "部署",
                "description": "指南",
                "content": "# 启动",
            },
        ),
    )
    assert result.status == 200
    assert result.payload == {
        "received": {
            "workspace_id": "project-a",
            "request_id": "req-1",
            "title": "部署",
            "description": "指南",
            "content": "# 启动",
        }
    }


def test_project_document_create_maps_source_paths() -> None:
    handler = MemorySettingsHandler(
        _operation(project_document_create=lambda **kwargs: {"received": kwargs})
    )
    result = handler.handle(
        "project-document-create",
        SettingsRequest(
            query={},
            payload={
                "workspaceId": "project-a",
                "requestId": "req-1",
                "title": "部署",
                "content": "# 启动",
                "sourcePaths": ["docs/start.md"],
            },
        ),
    )
    assert result.payload["received"]["source_paths"] == ["docs/start.md"]


def test_project_document_update_maps_source_paths_patch() -> None:
    handler = MemorySettingsHandler(
        _operation(project_document_update=lambda **kwargs: {"received": kwargs})
    )
    result = handler.handle(
        "project-document-update",
        SettingsRequest(
            query={},
            payload={
                "workspaceId": "project-a",
                "requestId": "req-1",
                "id": "doc",
                "expectedRevision": 2,
                "sourcePaths": [],
            },
        ),
    )
    assert result.payload["received"]["source_paths"] == []


def test_project_document_domain_error_keeps_machine_readable_code() -> None:
    def fail(**_kwargs: Any) -> dict[str, Any]:
        from nanobot.webui.settings_contracts import WebUISettingsError

        error = WebUISettingsError("项目不存在", status=404)
        error.code = "PROJECT_REQUIRED"
        error.details = {"workspaceId": "missing"}
        raise error

    handler = MemorySettingsHandler(_operation(project_documents_list=fail))
    result = handler.handle(
        "project-documents-list",
        SettingsRequest(query={"workspaceId": ["missing"]}),
    )
    assert result.status == 404
    assert result.code == "PROJECT_REQUIRED"
    assert result.details == {"workspaceId": "missing"}


def test_project_document_update_requires_revision_and_patch() -> None:
    handler = MemorySettingsHandler(_operation(project_document_update=lambda **kwargs: kwargs))
    missing_revision = handler.handle(
        "project-document-update",
        SettingsRequest(
            query={},
            payload={"workspaceId": "project-a", "requestId": "req-1", "id": "doc"},
        ),
    )
    assert missing_revision.status == 400

    missing_patch = handler.handle(
        "project-document-update",
        SettingsRequest(
            query={},
            payload={
                "workspaceId": "project-a",
                "requestId": "req-1",
                "id": "doc",
                "expectedRevision": 2,
            },
        ),
    )
    assert missing_patch.status == 400


def test_project_document_list_requires_workspace_and_accepts_query() -> None:
    handler = MemorySettingsHandler(
        _operation(project_documents_list=lambda **kwargs: {"received": kwargs})
    )
    missing_workspace = handler.handle(
        "project-documents-list",
        SettingsRequest(query={}),
    )
    assert missing_workspace.status == 400

    result = handler.handle(
        "project-documents-list",
        SettingsRequest(
            query={
                "workspaceId": ["project-a"],
                "status": ["archived"],
                "query": ["uv"],
                "cursor": ["next"],
            }
        ),
    )
    assert result.payload == {
        "received": {
            "workspace_id": "project-a",
            "status": "archived",
            "query": "uv",
            "cursor": "next",
        }
    }


def test_project_document_routes_are_registered_with_expected_transport() -> None:
    assert _SYSTEM_ROUTES["/api/settings/memory/project-documents/workspaces"] == (
        "project-documents-workspaces"
    )
    assert _SYSTEM_ROUTES["/api/settings/memory/project-documents"] == (
        "project-documents-list"
    )
    assert _SYSTEM_ROUTES["/api/settings/memory/project-documents/detail"] == (
        "project-document-detail"
    )
    for action, path in {
        "memory.project_document_create": "/api/settings/memory/project-documents/create",
        "memory.project_document_update": "/api/settings/memory/project-documents/update",
        "memory.project_document_archive": "/api/settings/memory/project-documents/archive",
        "memory.project_document_delete": "/api/settings/memory/project-documents/delete",
    }.items():
        assert _WEBUI_MUTATION_PATHS[action] == path
        assert path in _SETTINGS_MUTATION_PATHS


def test_project_document_delete_dispatches_revision_and_request() -> None:
    handler = MemorySettingsHandler(
        _operation(project_document_delete=lambda **kwargs: {"received": kwargs})
    )
    result = handler.handle(
        "project-document-delete",
        SettingsRequest(
            query={},
            payload={
                "workspaceId": "project-a",
                "requestId": "req-delete",
                "id": "document-id",
                "expectedRevision": 4,
            },
        ),
    )
    assert result.status == 200
    assert result.payload == {
        "received": {
            "workspace_id": "project-a",
            "id": "document-id",
            "request_id": "req-delete",
            "expected_revision": 4,
        }
    }

