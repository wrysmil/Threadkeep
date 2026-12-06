"""记忆空间 WebUI 接口：列空间、建空间、改空间、按空间筛记忆。"""

from functools import partial
from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.repository import get_memory
from threadkeep.webui import memory_api
from threadkeep.webui.memory_routes import MemorySettingsHandler, MemorySettingsOperations
from threadkeep.webui.memory_services import MemoryServices
from threadkeep.webui.settings_contracts import SettingsRequest, WebUISettingsError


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
    )


def test_list_spaces_seeds_default(services: MemoryServices) -> None:
    result = memory_api.list_spaces_payload(services)
    assert result["default_space_id"] == "space-default:default"
    assert result["spaces"][0]["name"] == "默认空间"
    assert result["spaces"][0]["memory_count"] == 0


def test_create_space_rejects_blank_name(services: MemoryServices) -> None:
    with pytest.raises(WebUISettingsError):
        memory_api.create_space(services, name="   ")


def test_create_and_update_space(services: MemoryServices) -> None:
    created = memory_api.create_space(services, name="项目复盘", description="决策与教训")
    space_id = created["space"]["id"]
    updated = memory_api.update_space(services, space_id=space_id, name="复盘", enabled=False)
    assert updated["space"]["name"] == "复盘"
    assert updated["space"]["enabled"] is False


def test_memory_in_named_space_is_cold(services: MemoryServices) -> None:
    space = memory_api.create_space(services, name="项目")["space"]
    created = memory_api.create_memory(services, content="空间规则", space=space["id"])
    assert created["memory"]["space_id"] == space["id"]
    with services.database.connect() as conn:
        row = get_memory(conn, created["memory"]["id"])
    assert row is not None
    assert row.metadata["hot_member"] is False


def test_memory_create_with_space_and_list_filter(services: MemoryServices) -> None:
    space = memory_api.create_space(services, name="项目 A")["space"]
    memory_api.create_memory(services, content="记住 A 的端口", space=space["id"])
    memory_api.create_memory(services, content="记住 B 的端口", space=None)
    filtered = memory_api.list_memories_payload(services, space=space["id"])
    assert [item["content"] for item in filtered["items"]] == ["记住 A 的端口"]
    assert filtered["items"][0]["space_id"] == space["id"]


def test_memory_create_unknown_space_is_404(services: MemoryServices) -> None:
    with pytest.raises(WebUISettingsError) as exc:
        memory_api.create_memory(services, content="x", space="missing")
    assert exc.value.status == 404


def test_memory_create_infers_workspace_from_space(services: MemoryServices) -> None:
    other = MemoryServices(workspace_id="ws-a", database=services.database)
    space = memory_api.create_space(other, name="工作区空间")["space"]
    created = memory_api.create_memory(other, content="记住工作区约定", space=space["id"])
    assert created["memory"]["workspace_id"] == "ws-a"
    assert created["memory"]["space_id"] == space["id"]


def test_handler_routes_space_actions(services: MemoryServices) -> None:
    handler = MemorySettingsHandler(_ops(services))
    listed = handler.handle("memory-spaces", SettingsRequest(query={}, payload={}))
    assert listed.status == 200
    created = handler.handle(
        "memory-space-create",
        SettingsRequest(query={}, payload={"name": "研究"}),
    )
    assert created.status == 200
    assert created.payload["space"]["name"] == "研究"


def _seed_overflow(services: MemoryServices, count: int = 21) -> None:
    from threadkeep.memory.models import Memory, MemoryType
    from threadkeep.memory.repository import add_memory

    types = (MemoryType.RULE, MemoryType.FACT, MemoryType.PREFERENCE)
    with services.database.connect() as conn:
        for index in range(count):
            add_memory(
                conn,
                Memory(
                    id=f"ov{index:03d}",
                    content=f"规则 {index}：" + "需要长期遵守的细节" * 25,
                    created_at="2026-11-30T00:00:00+00:00",
                    updated_at="2026-11-30T00:00:00+00:00",
                    type=types[index % len(types)],
                    importance_score=0.9 - (index % 7) * 0.05,
                    workspace_id="default",
                ),
            )


def test_transfer_overflow_payload_moves_entries(services: MemoryServices) -> None:
    _seed_overflow(services)

    result = memory_api.transfer_overflow_payload(services)

    assert result["status"] == "ok"
    assert result["space_id"] == "space-default:default"
    assert result["receipts"]
    receipt = result["receipts"][0]
    assert receipt["index_state"] == "pending"
    assert receipt["space_name"] == "默认空间"


def test_transfer_overflow_into_named_space(services: MemoryServices) -> None:
    space = memory_api.create_space(services, name="归档区")["space"]
    _seed_overflow(services)

    result = memory_api.transfer_overflow_payload(services, space_id=space["id"])

    assert result["space_id"] == space["id"]
    assert {receipt["space_id"] for receipt in result["receipts"]} == {space["id"]}


def test_transfer_overflow_without_overflow_is_noop(services: MemoryServices) -> None:
    result = memory_api.transfer_overflow_payload(services)

    assert result["status"] == "noop"
    assert result["receipts"] == []


def test_transfer_overflow_unknown_space_is_404(services: MemoryServices) -> None:
    with pytest.raises(WebUISettingsError) as exc:
        memory_api.transfer_overflow_payload(services, space_id="missing")
    assert exc.value.status == 404


def test_handler_routes_transfer_overflow(services: MemoryServices) -> None:
    _seed_overflow(services)
    handler = MemorySettingsHandler(_ops(services))

    result = handler.handle(
        "memory-space-transfer-overflow",
        SettingsRequest(query={}, payload={"space": "space-default:default"}),
    )

    assert result.status == 200
    assert result.payload["receipts"]
