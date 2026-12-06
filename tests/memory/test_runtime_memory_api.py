"""运行时记忆管理 API 与路由登记。"""

from pathlib import Path

import pytest

from threadkeep.webui import memory_api
from threadkeep.webui.memory_services import MemoryServices
from threadkeep.webui.settings_contracts import WebUISettingsError


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    return MemoryServices.for_workspace("default", tmp_path)


def test_upsert_then_list_roundtrip(services):
    created = memory_api.runtime_memory_upsert_payload(
        services, action="add", target="user", content="回复先给结论"
    )
    assert created["entry"]["content"] == "回复先给结论"
    listed = memory_api.runtime_memory_list_payload(services, target="user")
    assert len(listed["items"]) == 1
    assert listed["usage"]["limit"] == 4096


def test_profile_capacity_failure_is_a_structured_conflict(services):
    memory_api.runtime_memory_upsert_payload(
        services,
        action="add",
        target="user",
        content="existing-" + "p" * 4080,
    )

    with pytest.raises(WebUISettingsError) as error:
        memory_api.runtime_memory_upsert_payload(
            services, action="add", target="user", content="different-overflow",
        )

    assert error.value.status == 409
    assert error.value.code == "RUNTIME_MEMORY_CAPACITY_EXCEEDED"
    assert "容量" in error.value.message
    assert len(memory_api.runtime_memory_list_payload(services, target="user")["items"]) == 1


def test_duplicate_add_reports_message(services):
    memory_api.runtime_memory_upsert_payload(
        services, action="add", target="user", content="回复先给结论"
    )
    again = memory_api.runtime_memory_upsert_payload(
        services, action="add", target="user", content="回复先给结论"
    )
    assert again["message"] == "Entry already exists (no duplicate added)."
    assert len(memory_api.runtime_memory_list_payload(services, target="user")["items"]) == 1


def test_delete_removes_entry(services):
    created = memory_api.runtime_memory_upsert_payload(
        services, action="add", target="memory", content="临时规则"
    )
    deleted = memory_api.runtime_memory_delete_payload(services, id=created["entry"]["id"])
    assert deleted["deleted"] == created["entry"]["id"]
    assert memory_api.runtime_memory_list_payload(services, target="memory")["items"] == []


def test_delete_requires_existing_id(services):
    with pytest.raises(ValueError, match="不存在"):
        memory_api.runtime_memory_delete_payload(services, id="missing")


def test_list_rejects_unknown_target(services):
    with pytest.raises(ValueError, match="target"):
        memory_api.runtime_memory_list_payload(services, target="episode")


def test_route_table_registers_runtime_memory_actions():
    from threadkeep.webui import memory_routes
    from threadkeep.webui.settings_routes import _MEMORY_MUTATION_PATHS, _SYSTEM_ROUTES

    assert {
        "runtime-memory-list",
        "runtime-memory-upsert",
        "runtime-memory-delete",
    } <= set(memory_routes.MEMORY_ACTION_NAMES)
    assert "/api/settings/memory/runtime-memory/upsert" in _MEMORY_MUTATION_PATHS
    assert "/api/settings/memory/runtime-memory/delete" in _MEMORY_MUTATION_PATHS
    assert _SYSTEM_ROUTES["/api/settings/memory/runtime-memory"] == "runtime-memory-list"


def test_list_can_select_a_known_workspace(services):
    """工作区选择：工作记忆按选定工作区读，画像始终全局。"""
    memory_api.runtime_memory_upsert_payload(
        services, action="add", target="memory", content="默认区规则"
    )
    memory_api.runtime_memory_upsert_payload(
        services, action="add", target="memory", content="A 区规则", workspace_id="ws-a"
    )
    default_view = memory_api.runtime_memory_list_payload(services, target="memory")
    a_view = memory_api.runtime_memory_list_payload(
        services, target="memory", workspace_id="ws-a"
    )

    assert [item["content"] for item in default_view["items"]] == ["默认区规则"]
    assert [item["content"] for item in a_view["items"]] == ["A 区规则"]
    assert a_view["workspace_id"] == "ws-a"
    # 选择器选项同时包含默认区与已登记工作区
    ids = [option["id"] for option in a_view["workspaces"]]
    assert ids[0] == "default"
    assert "ws-a" in ids


def test_list_rejects_unknown_workspace(services):
    with pytest.raises(ValueError, match="工作区"):
        memory_api.runtime_memory_list_payload(
            services, target="memory", workspace_id="not-a-workspace"
        )


def test_upsert_into_selected_workspace_keeps_profile_global(services):
    created = memory_api.runtime_memory_upsert_payload(
        services, action="add", target="memory", content="A 区约定", workspace_id="ws-a"
    )
    assert created["entry"]["workspace_id"] == "ws-a"

    profile = memory_api.runtime_memory_upsert_payload(
        services, action="add", target="user", content="回复先给结论", workspace_id="ws-a"
    )
    assert profile["entry"]["workspace_id"] == "default"
    assert [
        item["content"]
        for item in memory_api.runtime_memory_list_payload(services, target="user")["items"]
    ] == ["回复先给结论"]


def test_listing_includes_registered_projects(services):
    """没写过记忆的项目也要出现在工作区下拉里。"""
    from dataclasses import replace

    with_project = replace(
        services,
        project_scopes=lambda: [{"id": "ws-proj", "name": "threadkeep", "path": "/tmp/threadkeep"}],
    )
    listing = memory_api.runtime_memory_list_payload(with_project, target="memory")
    ids = [option["id"] for option in listing["workspaces"]]
    assert ids[0] == "default"
    assert "ws-proj" in ids
    assert next(o for o in listing["workspaces"] if o["id"] == "ws-proj")["name"] == "threadkeep"


def test_project_scope_provider_reads_sidebar_projects(tmp_path, monkeypatch):
    """侧栏项目（含没写过记忆的新项目）都要出现在工作区选项里。"""
    from threadkeep.memory.provenance import memory_workspace_id
    from threadkeep.webui import gateway_services, sidebar_state

    project = tmp_path / "threadkeep"
    project.mkdir()
    monkeypatch.setattr(
        sidebar_state,
        "read_webui_sidebar_state",
        lambda: {"project_entries": [{"path": str(project), "name": "threadkeep"}]},
    )

    provider = gateway_services.project_scope_provider()
    scopes = provider()

    assert scopes == [{"id": memory_workspace_id(str(project)), "name": "threadkeep"}]


def test_project_name_overrides_fallback_label(services):
    """同一工作区先有兜底名、后有项目名时，应显示项目名。"""
    from dataclasses import replace

    from threadkeep.memory.models import RuntimeMemoryEntry, RuntimeMemoryTarget
    from threadkeep.memory.repository import add_runtime_memory

    wid = "ws-1234567890"
    with services.database.connect() as conn:
        add_runtime_memory(
            conn,
            RuntimeMemoryEntry(
                id="e1",
                target=RuntimeMemoryTarget.MEMORY,
                content="项目规则",
                workspace_id=wid,
            ),
        )

    with_project = replace(services, project_scopes=lambda: [{"id": wid, "name": "threadkeep"}])
    listing = memory_api.runtime_memory_list_payload(with_project, target="memory", workspace_id=wid)
    option = next(item for item in listing["workspaces"] if item["id"] == wid)
    assert option["name"] == "threadkeep"
