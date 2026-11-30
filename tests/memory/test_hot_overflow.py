"""热记忆超容转存：把投影放不下的条目转入记忆空间。"""

from pathlib import Path

import pytest

from nanobot.memory.database import MemoryDatabase
from nanobot.memory.lifecycle import MemoryLifecycle, select_core_facts
from nanobot.memory.models import Memory, MemoryType
from nanobot.memory.repository import add_memory, ensure_default_space, get_memory, list_memories
from nanobot.memory.space_transfer import transfer_hot_overflow
from nanobot.webui.memory_services import MemoryServices


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    # MemoryLifecycle 按 workspace 缓存单例；换临时目录时必须换掉，否则投影会写到上一个用例的库里。
    MemoryLifecycle._instances.clear()
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    yield MemoryServices(workspace_id="default", database=database)
    MemoryLifecycle._instances.clear()


_TYPES = (MemoryType.RULE, MemoryType.FACT, MemoryType.PREFERENCE)


def _fact(
    index: int,
    *,
    content: str | None = None,
    workspace_id: str = "default",
    metadata: dict | None = None,
) -> Memory:
    return Memory(
        id=f"m{index:03d}",
        content=content or f"规则 {index}：" + "需要长期遵守的细节" * 25,
        created_at="2026-11-30T00:00:00+00:00",
        updated_at="2026-11-30T00:00:00+00:00",
        type=_TYPES[index % len(_TYPES)],
        importance_score=0.9 - (index % 7) * 0.05,
        workspace_id=workspace_id,
        metadata=metadata or {},
    )


def _seed(services: MemoryServices, count: int = 21) -> None:
    with services.database.connect() as conn:
        for index in range(count):
            add_memory(conn, _fact(index))


def test_transfer_moves_overflow_into_default_space(services: MemoryServices) -> None:
    _seed(services)

    report = transfer_hot_overflow(services)

    assert report.status == "ok"
    assert report.receipts
    with services.database.connect() as conn:
        space = ensure_default_space(conn, "default")
        moved = [get_memory(conn, receipt.memory_id) for receipt in report.receipts]
        for receipt, memory in zip(report.receipts, moved):
            assert receipt.space_id == space.id
            assert receipt.space_name == space.name
            assert receipt.index_state == "pending"
            assert memory is not None
            assert memory.space_id == space.id
            assert memory.metadata["hot_member"] is False
            assert memory.metadata["provenance"]["generation_method"] == "hot_overflow"


def test_transferred_entries_leave_projection_but_stay_recallable(
    services: MemoryServices,
) -> None:
    _seed(services)
    lifecycle = MemoryLifecycle.for_workspace("default", services)
    report = transfer_hot_overflow(services)

    lifecycle.refresh_memory_md_sync("default")
    content = (services.database.workspace / "memory" / "MEMORY.md").read_text(encoding="utf-8")
    moved = set(report.memory_ids)
    assert all(memory_id not in content for memory_id in moved)
    with services.database.connect() as conn:
        hot_ids = {memory.id for memory in select_core_facts(conn, workspace_id="default")}
        stored_ids = {memory.id for memory in list_memories(conn, workspace_id="default")}
    assert not moved & hot_ids
    assert moved <= stored_ids


def test_no_overflow_leaves_everything_hot(services: MemoryServices) -> None:
    with services.database.connect() as conn:
        add_memory(conn, _fact(1, content="回复使用中文"))

    report = transfer_hot_overflow(services)

    assert report.status == "noop"
    assert report.receipts == []
    with services.database.connect() as conn:
        memory = get_memory(conn, "m001")
    assert memory is not None
    assert memory.metadata.get("hot_member", True) is True


def test_pinned_entries_are_never_transferred(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        add_memory(conn, _fact(999, metadata={"pinned": True}))

    report = transfer_hot_overflow(services)

    assert "m999" not in report.memory_ids
    with services.database.connect() as conn:
        pinned = get_memory(conn, "m999")
        hot_ids = {memory.id for memory in select_core_facts(conn, workspace_id="default")}
    assert pinned is not None
    assert pinned.metadata == {"pinned": True}
    assert "m999" in hot_ids


def test_repeated_runs_converge_to_a_fitting_projection(services: MemoryServices) -> None:
    _seed(services)
    moved: list[str] = []
    reports = []

    for _ in range(10):
        report = transfer_hot_overflow(services)
        reports.append(report)
        if report.status == "noop":
            break
        moved.extend(report.memory_ids)

    assert reports[0].status == "ok"
    assert reports[-1].status == "noop"
    assert len(moved) == len(set(moved)), "同一进程里一条记忆只应转存一次"
    content = (services.database.workspace / "memory" / "MEMORY.md").read_text(encoding="utf-8")
    assert len(content) <= reports[-1].budget_chars
    with services.database.connect() as conn:
        hot_ids = {memory.id for memory in select_core_facts(conn, workspace_id="default")}
    assert not set(moved) & hot_ids


def test_other_workspace_is_untouched(services: MemoryServices) -> None:
    _seed(services)
    with services.database.connect() as conn:
        add_memory(conn, _fact(500, workspace_id="ws-a"))

    transfer_hot_overflow(services)

    with services.database.connect() as conn:
        other = get_memory(conn, "m500")
    assert other is not None
    assert other.space_id == ""
    assert other.workspace_id == "ws-a"
    assert other.metadata.get("hot_member", True) is True
