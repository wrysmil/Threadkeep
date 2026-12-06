"""记忆空间实体合并：预览、幂等导入、保留源、账本撤销。"""

from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Episode, Memory, MemorySpace, MemoryType
from threadkeep.memory.repository import (
    add_episode,
    add_memory,
    add_memory_space,
    ensure_default_space,
    get_memory,
    list_memories,
    update_memory,
)
from threadkeep.memory.space_merge import (
    ACTION_CREATED,
    ACTION_DEDUPED,
    list_merge_runs,
    merge_spaces,
    revert_merge,
)
from threadkeep.webui.memory_services import MemoryServices


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(workspace_id="default", database=database)


def _space(services: MemoryServices, space_id: str, name: str) -> None:
    with services.database.connect() as conn:
        add_memory_space(
            conn,
            MemorySpace(
                id=space_id,
                workspace_id="default",
                name=name,
                created_at="2026-11-30T00:00:00+00:00",
                updated_at="2026-11-30T00:00:00+00:00",
            ),
        )
        conn.commit()


def _memory(index: int, *, space_id: str, content: str | None = None) -> Memory:
    return Memory(
        id=f"m{index:03d}",
        content=content or f"记录-{index}",
        created_at="2026-11-30T00:00:00+00:00",
        updated_at="2026-11-30T00:00:00+00:00",
        type=MemoryType.FACT,
        importance_score=0.7,
        workspace_id="default",
        space_id=space_id,
    )


def _seed(services: MemoryServices) -> None:
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")
    _space(services, "space-src", "项目空间")
    with services.database.connect() as conn:
        add_memory(conn, _memory(1, space_id="space-src"))
        add_memory(conn, _memory(2, space_id="space-src"))
        add_memory(conn, _memory(3, space_id="space-src"))
        add_memory(conn, _memory(4, space_id=target.id, content="记录-1"))
        conn.commit()


def test_preview_does_not_write(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")

    report = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=True
    )

    assert report.dry_run is True
    assert report.id == ""
    assert report.created_count == 2
    assert report.deduped_count == 1
    with services.database.connect() as conn:
        assert list_merge_runs(conn, workspace_id="default") == []
        assert len(list_memories(conn, workspace_id="default")) == 4


def test_merge_creates_copies_and_keeps_source(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")

    report = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=False
    )

    assert report.id.startswith("spm-")
    assert report.created_count == 2
    assert report.deduped_count == 1
    with services.database.connect() as conn:
        source_ids = {item.id for item in list_memories(conn, workspace_id="default", limit=None)}
        copies = [
            item
            for item in list_memories(conn, workspace_id="default", limit=None)
            if item.space_id == target.id and item.source == "space_merge"
        ]
        runs = list_merge_runs(conn, workspace_id="default")
    assert len(copies) == 2
    assert len(source_ids) == 6
    assert {item.metadata["merge"]["source_memory_id"] for item in copies} == {"m002", "m003"}
    assert runs[0]["status"] == "applied"


def test_merge_is_idempotent(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")

    first = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=False
    )
    second = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=False
    )

    assert first.created_count == 2
    assert second.created_count == 0
    assert second.deduped_count == 3
    with services.database.connect() as conn:
        copies = [
            item
            for item in list_memories(conn, workspace_id="default", limit=None)
            if item.source == "space_merge"
        ]
    assert len(copies) == 2


def test_revert_removes_only_created_copies(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")

    report = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=False
    )
    result = revert_merge(services, report.id)

    assert result["removed"] == 2
    assert result["conflicts"] == 0
    with services.database.connect() as conn:
        remaining = list_memories(conn, workspace_id="default", limit=None)
        runs = list_merge_runs(conn, workspace_id="default")
    assert {item.id for item in remaining} == {"m001", "m002", "m003", "m004"}
    assert runs[0]["status"] == "reverted"
    with pytest.raises(ValueError):
        revert_merge(services, report.id)


def test_revert_skips_edited_copies(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")
    report = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=False
    )
    created = [item for item in report.items if item.action == ACTION_CREATED]
    with services.database.connect() as conn:
        edited = get_memory(conn, created[0].target_memory_id)
        assert edited is not None
        edited.metadata = {"note": "用户改过"}
        conn.execute(
            "UPDATE memories SET metadata = ? WHERE id = ?",
            ('{"note": "用户改过"}', edited.id),
        )
        conn.commit()

    result = revert_merge(services, report.id)

    assert result["removed"] == 1
    assert result["conflicts"] == 1
    with services.database.connect() as conn:
        assert get_memory(conn, edited.id) is not None


def test_revert_preserves_content_edited_copy(services: MemoryServices) -> None:
    """走真实编辑路径：只改正文的副本也必须保留。"""
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")
    report = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=False
    )
    created = [item for item in report.items if item.action == ACTION_CREATED]
    with services.database.connect() as conn:
        update_memory(conn, created[0].target_memory_id, content="用户改过的正文")
        conn.commit()

    result = revert_merge(services, report.id)

    assert result["removed"] == 1
    assert result["conflicts"] == 1
    with services.database.connect() as conn:
        kept = get_memory(conn, created[0].target_memory_id)
    assert kept is not None
    assert kept.content == "用户改过的正文"


def test_merge_preserves_origin_and_superseded_fields(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")
        add_episode(
            conn,
            Episode(
                id="ep-1",
                session_id="s-1",
                summary="来源回合",
                started_at="2026-11-30T00:00:00+00:00",
                ended_at="2026-11-30T00:01:00+00:00",
                workspace_id="default",
            ),
        )
        conn.execute(
            "UPDATE memories SET superseded_by = ?, source_episode_id = ?, access_count = ? "
            "WHERE id = ?",
            ("m001", "ep-1", 3, "m002"),
        )
        conn.commit()
    report = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=False
    )
    copy_id = next(
        item.target_memory_id
        for item in report.items
        if item.source_memory_id == "m002"
    )
    with services.database.connect() as conn:
        copy = get_memory(conn, copy_id)
    assert copy is not None
    assert copy.superseded_by == "m001"
    assert copy.source_episode_id == "ep-1"
    assert copy.access_count == 3
    assert copy.metadata["hot_member"] is False


def test_merge_skips_manual_note_records(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")
        add_memory(
            conn,
            Memory(
                id="core-note:default",
                content="用户手写笔记",
                created_at="2026-11-30T00:00:00+00:00",
                updated_at="2026-11-30T00:00:00+00:00",
                type=MemoryType.FACT,
                workspace_id="default",
                space_id="space-src",
            ),
        )
        conn.commit()

    report = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=True
    )

    assert all(item.source_memory_id != "core-note:default" for item in report.items)
    assert report.created_count == 2


def test_validation_errors(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")

    with pytest.raises(ValueError):
        merge_spaces(services, source_space_id="space-src", target_space_id="space-src")
    with pytest.raises(LookupError):
        merge_spaces(services, source_space_id="missing", target_space_id=target.id)
    with pytest.raises(LookupError):
        revert_merge(services, "spm-missing")


def test_deduped_items_are_recorded(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        target = ensure_default_space(conn, workspace_id="default")
    report = merge_spaces(
        services, source_space_id="space-src", target_space_id=target.id, dry_run=True
    )
    deduped = [item for item in report.items if item.action == ACTION_DEDUPED]
    assert deduped and deduped[0].target_memory_id == "m004"
