"""项目档案与复盘建议的 WebUI 接口与路由登记。"""

from functools import partial
from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.webui import memory_api
from threadkeep.webui.memory_api import WebUIMemoryError
from threadkeep.webui.memory_routes import MemorySettingsHandler, MemorySettingsOperations
from threadkeep.webui.memory_services import MemoryServices
from threadkeep.webui.settings_contracts import SettingsRequest


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(workspace_id="default", database=database)


def _ops(services: MemoryServices) -> MemorySettingsOperations:
    return MemorySettingsOperations(
        list_memories=partial(memory_api.list_memories_payload, services),
        search_memories=partial(memory_api.search_memories_payload, services),
        fetch_memory=partial(memory_api.fetch_memory_payload, services),
        list_episodes=partial(memory_api.list_episodes_payload, services),
        fetch_episode=partial(memory_api.fetch_episode_payload, services),
        fetch_scratchpad=partial(memory_api.scratchpad_payload, services),
        fetch_stats=partial(memory_api.stats_payload, services),
        create_memory=partial(memory_api.create_memory, services),
        update_memory=partial(memory_api.update_memory, services),
        delete_memory=partial(memory_api.delete_memory, services),
        update_episode=partial(memory_api.update_episode, services),
        delete_episode=partial(memory_api.delete_episode, services),
        save_scratchpad=partial(memory_api.save_scratchpad, services),
        reindex_vector=partial(memory_api.reindex_vector, services),
        sync_vector=partial(memory_api.sync_vector, services),
        refresh_memory_md=partial(memory_api.refresh_memory_md, services),
        get_memory_md_content=partial(memory_api.get_memory_md_content, services),
        list_spaces=partial(memory_api.list_spaces_payload, services),
        create_space=partial(memory_api.create_space, services),
        update_space=partial(memory_api.update_space, services),
        transfer_overflow=partial(memory_api.transfer_overflow_payload, services),
        list_documents=partial(memory_api.list_documents_payload, services),
        fetch_document=partial(memory_api.fetch_document_payload, services),
        create_document=partial(memory_api.create_document_payload, services),
        update_document=partial(memory_api.update_document_payload, services),
        archive_document=partial(memory_api.archive_document_payload, services),
        restore_document=partial(memory_api.restore_document_payload, services),
        export_document=partial(memory_api.export_document_payload, services),
        list_suggestions=partial(memory_api.list_suggestions_payload, services),
        run_memory_review=partial(memory_api.run_memory_review_payload, services),
        accept_suggestion=partial(memory_api.accept_suggestion_payload, services),
        reject_suggestion=partial(memory_api.reject_suggestion_payload, services),
    )


def _request(_action: str, **payload) -> SettingsRequest:
    return SettingsRequest(query={}, payload=payload)


def test_document_is_not_visible_from_other_workspace(services: MemoryServices) -> None:
    created = memory_api.create_document_payload(services, title="T", body="B")
    other = MemoryServices(workspace_id="ws-b", database=services.database)
    with pytest.raises(WebUIMemoryError) as exc:
        memory_api.fetch_document_payload(other, created["document"]["id"])
    assert exc.value.status == 404


def test_document_crud_through_payloads(services: MemoryServices) -> None:
    created = memory_api.create_document_payload(
        services, title="记忆空间设计", body="正文", summary="摘要", tags=["设计"]
    )
    document = created["document"]
    assert document["version"] == 1
    assert document["status"] == "active"

    fetched = memory_api.fetch_document_payload(services, document["id"])
    assert [item["version"] for item in fetched["versions"]] == [1]

    updated = memory_api.update_document_payload(
        services, document["id"], expected_version=1, body="新正文"
    )
    assert updated["document"]["version"] == 2

    with pytest.raises(WebUIMemoryError) as conflict:
        memory_api.update_document_payload(
            services, document["id"], expected_version=1, body="再来"
        )
    assert conflict.value.status == 409

    archived = memory_api.archive_document_payload(
        services, document["id"], expected_version=2
    )
    assert archived["document"]["status"] == "archived"
    listed = memory_api.list_documents_payload(services, status="archived")
    assert [item["id"] for item in listed["documents"]] == [document["id"]]

    exported = memory_api.export_document_payload(services, document["id"])
    assert exported["markdown"].startswith("# 记忆空间设计")


def test_missing_document_returns_404(services: MemoryServices) -> None:
    with pytest.raises(WebUIMemoryError) as missing:
        memory_api.fetch_document_payload(services, "doc-missing")
    assert missing.value.status == 404


def test_review_run_and_accept_through_handler(services: MemoryServices) -> None:
    handler = MemorySettingsHandler(_ops(services))
    run = handler.handle(
        "memory-review-run",
        _request(
            "memory-review-run",
            session_id="s1",
            turn_id="t1",
            evidence={"corrections": ["先读文件再改"]},
        ),
    )
    assert run.status == 200
    created = run.payload["created"]
    assert len(created) == 1

    listed = handler.handle("memory-suggestions", _request("memory-suggestions"))
    assert listed.payload["suggestions"][0]["status"] == "pending"

    accepted = handler.handle(
        "memory-suggestion-accept",
        _request("memory-suggestion-accept", id=created[0]["id"]),
    )
    assert accepted.status == 200
    assert accepted.payload["memory_id"]

    rejected = handler.handle(
        "memory-suggestion-reject",
        _request("memory-suggestion-reject", id=created[0]["id"], reason="再来一次"),
    )
    assert rejected.status == 409


def test_document_update_requires_positive_version(services: MemoryServices) -> None:
    handler = MemorySettingsHandler(_ops(services))
    created = memory_api.create_document_payload(services, title="标题")["document"]
    result = handler.handle(
        "memory-document-update",
        _request("memory-document-update", id=created["id"], expected_version=0, body="x"),
    )
    assert result.status == 400


def test_document_routes_are_registered() -> None:
    import threadkeep.agent  # noqa: F401  先完整加载 agent，绕开既有循环导入
    from threadkeep.webui.settings_routes import _MEMORY_MUTATION_PATHS, _SYSTEM_ROUTES
    from threadkeep.webui.ws_http import _WEBUI_MUTATION_PATHS

    assert _SYSTEM_ROUTES["/api/settings/memory/documents"] == "memory-documents"
    assert (
        _SYSTEM_ROUTES["/api/settings/memory/suggestions/accept"]
        == "memory-suggestion-accept"
    )
    assert "/api/settings/memory/documents/create" in _MEMORY_MUTATION_PATHS
    assert (
        _WEBUI_MUTATION_PATHS["memory.document.create"]
        == "/api/settings/memory/documents/create"
    )
    assert (
        _WEBUI_MUTATION_PATHS["memory.suggestion.accept"]
        == "/api/settings/memory/suggestions/accept"
    )
