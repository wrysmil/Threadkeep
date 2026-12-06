"""热记忆超容转存：把投影放不下的条目转入记忆空间。"""

from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.lifecycle import MemoryLifecycle, select_core_facts
from threadkeep.memory.models import Memory, MemorySpace, MemoryType
from threadkeep.memory.repository import (
    add_memory,
    add_memory_space,
    ensure_default_space,
    get_memory,
    list_memories,
)
from threadkeep.memory.space_transfer import transfer_hot_overflow
from threadkeep.webui.memory_services import MemoryServices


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


def test_quota_dropped_entries_are_not_transferred(services: MemoryServices) -> None:
    """分段 Top-K 只是展示配额，不应被当作超容转存。"""
    with services.database.connect() as conn:
        for index in range(6):
            memory = _fact(index, content=f"短事实 {index}：回复使用中文")
            memory.type = MemoryType.FACT
            add_memory(conn, memory)

    report = transfer_hot_overflow(services)

    assert report.status == "noop"
    assert report.receipts == []


def test_pinned_entries_consume_projection_budget(services: MemoryServices) -> None:
    with services.database.connect() as conn:
        for index in range(3):
            add_memory(
                conn,
                _fact(
                    100 + index,
                    content="固定规则：" + "必须遵守" * 100,
                    metadata={"pinned": True},
                ),
            )
        for index in range(4):
            add_memory(
                conn,
                _fact(200 + index, content=f"普通事实 {index}：" + "细节" * 40),
            )

    report = transfer_hot_overflow(services)

    assert report.status == "ok"
    assert report.receipts
    assert all(memory_id.startswith("m2") for memory_id in report.memory_ids)
    content = (services.database.workspace / "memory" / "MEMORY.md").read_text(encoding="utf-8")
    assert len(content) <= report.budget_chars


def test_non_default_space_entries_stay_out_of_core_projection(
    services: MemoryServices,
) -> None:
    with services.database.connect() as conn:
        add_memory_space(
            conn, MemorySpace(id="space-cold", workspace_id="default", name="项目空间")
        )
        cold = _fact(300, content="空间规则：只在召回时使用")
        cold.space_id = "space-cold"
        add_memory(conn, cold)
        add_memory(conn, _fact(301, content="热规则：每轮注入"))
        hot = select_core_facts(conn, workspace_id="default")

    hot_ids = {memory.id for memory in hot}
    assert "m300" not in hot_ids
    assert "m301" in hot_ids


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
