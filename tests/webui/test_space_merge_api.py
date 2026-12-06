"""记忆空间合并 API：预览、执行、历史与撤销。"""

from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory, MemorySpace, MemoryType
from threadkeep.memory.repository import add_memory, add_memory_space, ensure_default_space
from threadkeep.webui import memory_api
from threadkeep.webui.memory_services import MemoryServices


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(workspace_id="default", database=database)


def _seed(services: MemoryServices) -> str:
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")
        add_memory_space(
            conn,
            MemorySpace(
                id="space-src",
                workspace_id="default",
                name="项目空间",
                created_at="2026-11-30T00:00:00+00:00",
                updated_at="2026-11-30T00:00:00+00:00",
            ),
        )
        for index in (1, 2):
            add_memory(
                conn,
                Memory(
                    id=f"m{index:03d}",
                    content=f"记录-{index}",
                    created_at="2026-11-30T00:00:00+00:00",
                    updated_at="2026-11-30T00:00:00+00:00",
                    type=MemoryType.FACT,
                    workspace_id="default",
                    space_id="space-src",
                ),
            )
        conn.commit()
    return target.id


def test_merge_preview_payload(services: MemoryServices) -> None:
    target_id = _seed(services)

    payload = memory_api.merge_spaces_payload(
        services, source="space-src", target=target_id, dry_run=True
    )

    merge = payload["merge"]
    assert merge["dry_run"] is True
    assert merge["source_space_name"] == "项目空间"
    assert merge["created_count"] == 2
    assert merge["id"] == ""

    runs = memory_api.list_merge_runs_payload(services)["runs"]
    assert runs == []


def test_merge_and_revert_payload(services: MemoryServices) -> None:
    target_id = _seed(services)

    merge = memory_api.merge_spaces_payload(
        services, source="space-src", target=target_id, dry_run=False
    )["merge"]
    assert merge["created_count"] == 2

    runs = memory_api.list_merge_runs_payload(services)["runs"]
    assert len(runs) == 1
    assert runs[0]["status"] == "applied"

    result = memory_api.revert_merge_payload(services, merge["id"])["run"]
    assert result["removed"] == 2
    assert result["conflicts"] == 0
    assert memory_api.list_merge_runs_payload(services)["runs"][0]["status"] == "reverted"


def test_merge_requires_both_spaces(services: MemoryServices) -> None:
    target_id = _seed(services)
    with pytest.raises(memory_api.WebUIMemoryError) as exc:
        memory_api.merge_spaces_payload(services, source="", target=target_id)
    assert exc.value.status == 400

    with pytest.raises(memory_api.WebUIMemoryError) as exc:
        memory_api.merge_spaces_payload(services, source="space-src", target="space-src")
    assert exc.value.status == 400


def test_merge_unknown_space_is_404(services: MemoryServices) -> None:
    with pytest.raises(memory_api.WebUIMemoryError) as exc:
        memory_api.merge_spaces_payload(services, source="space-src", target="space-missing")
    assert exc.value.status == 404


def test_revert_unknown_run_is_404(services: MemoryServices) -> None:
    with pytest.raises(memory_api.WebUIMemoryError) as exc:
        memory_api.revert_merge_payload(services, "spm-missing")
    assert exc.value.status == 404


def _routes():
    import threadkeep.agent  # noqa: F401  先完整加载 agent，绕开既有循环导入
    from threadkeep.webui.settings_routes import _MEMORY_MUTATION_PATHS, _SYSTEM_ROUTES
    from threadkeep.webui.ws_http import _WEBUI_MUTATION_PATHS

    return _MEMORY_MUTATION_PATHS, _SYSTEM_ROUTES, _WEBUI_MUTATION_PATHS


def test_merge_routes_are_registered() -> None:
    mutation_paths, system_routes, ws_paths = _routes()
    assert system_routes["/api/settings/memory/spaces/merge"] == "memory-space-merge"
    assert system_routes["/api/settings/memory/spaces/merges"] == "memory-space-merges"
    assert system_routes["/api/settings/memory/spaces/merge/revert"] == "memory-space-merge-revert"
    assert "/api/settings/memory/spaces/merge" in mutation_paths
    assert "/api/settings/memory/spaces/merge/revert" in mutation_paths
    assert ws_paths["memory.space.merge"] == "/api/settings/memory/spaces/merge"
    assert ws_paths["memory.space.mergeRevert"] == "/api/settings/memory/spaces/merge/revert"
