"""热记忆超容转存：投影放不下的条目转入记忆空间。

压缩与去重仍由 Dream 整理和 ``run_consolidation`` 负责；本模块只做一件事：
在 ``MEMORY.md`` 渲染预算装不下时，把被裁掉的条目移到所属工作区的记忆空间，
撤下热记忆成员资格（``metadata["hot_member"] = False``），保留可检索性。

被转存的条目不会被删除：它们换到空间里，仍可按工作区与空间被召回，随时能改
回热记忆或换一个目标空间。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from loguru import logger

from threadkeep.memory.lifecycle import (
    MEMORY_MD_MAX_CHARS,
    MemoryLifecycle,
    read_core_note,
    select_core_facts,
)
from threadkeep.memory.models import Memory
from threadkeep.memory.repository import (
    ensure_default_space,
    get_memory_space,
    update_memory,
)
from threadkeep.webui.memory_services import MemoryServices

HOT_MEMBER_KEY = "hot_member"
HOT_OVERFLOW_SOURCE = "hot_overflow"
PINNED_KEY = "pinned"


@dataclass(frozen=True)
class OverflowReceipt:
    """一条转存回执：去了哪个空间、索引是否跟上。"""

    memory_id: str
    space_id: str
    space_name: str
    index_state: str


@dataclass
class OverflowReport:
    """一次超容转存的结果。"""

    workspace_id: str
    status: str = "noop"
    space_id: str = ""
    space_name: str = ""
    budget_chars: int = MEMORY_MD_MAX_CHARS
    receipts: list[OverflowReceipt] = field(default_factory=list)

    @property
    def memory_ids(self) -> list[str]:
        return [receipt.memory_id for receipt in self.receipts]


def _is_hot(memory: Memory) -> bool:
    return memory.metadata.get(HOT_MEMBER_KEY) is not False


def _is_pinned(memory: Memory) -> bool:
    return bool(memory.metadata.get(PINNED_KEY))


def _transferred_metadata(memory: Memory, *, space_id: str) -> dict[str, object]:
    metadata = dict(memory.metadata)
    metadata[HOT_MEMBER_KEY] = False
    provenance = dict(metadata.get("provenance") or {})
    provenance["generation_method"] = HOT_OVERFLOW_SOURCE
    provenance["trigger_mode"] = HOT_OVERFLOW_SOURCE
    provenance["space_id"] = space_id
    metadata["provenance"] = provenance
    metadata["index_state"] = "pending"
    return metadata


def transfer_hot_overflow(
    services: MemoryServices,
    *,
    target_space_id: str | None = None,
) -> OverflowReport:
    """把投影放不下的热条目转入记忆空间。

    Args:
        services: 当前工作区的记忆服务。
        target_space_id: 目标空间；缺省为工作区的默认空间。

    Returns:
        含回执的报告；没有溢出时 ``status="noop"``，不写库。
    """
    report = OverflowReport(workspace_id=services.workspace_id)
    lifecycle = MemoryLifecycle.for_workspace(services.workspace_id, services)

    with services.database.connect() as conn:
        # 默认空间是按需创建的；先播种，再校验目标，避免「列过空间才可用」的时序坑。
        default_space = ensure_default_space(conn, services.workspace_id)
        if target_space_id:
            space = get_memory_space(conn, target_space_id)
            if space is None or space.workspace_id != services.workspace_id:
                raise ValueError(f"记忆空间不存在或不属于当前工作区：{target_space_id}")
            if not space.enabled:
                raise ValueError(f"记忆空间已停用：{target_space_id}")
        else:
            space = default_space
        report.space_id = space.id
        report.space_name = space.name

        facts = select_core_facts(conn, workspace_id=services.workspace_id, include_note=False)
        pinned = [memory for memory in facts if _is_pinned(memory) or not _is_hot(memory)]
        candidates = [memory for memory in facts if _is_hot(memory) and not _is_pinned(memory)]
        note = read_core_note(conn, services.workspace_id)
        note_text = note.content.strip() if note is not None else ""
        needs_review = bool(note.metadata.get("needs_review")) if note is not None else False

        kept, _quota_dropped, dropped = lifecycle.plan_hot_projection(
            candidates,
            note_text,
            needs_review=needs_review,
            reserved=pinned,
        )
        report.budget_chars = MEMORY_MD_MAX_CHARS
        if not dropped:
            return report

        for memory in dropped:
            update_memory(
                conn,
                memory.id,
                metadata=_transferred_metadata(memory, space_id=space.id),
                space_id=space.id,
            )
            report.receipts.append(
                OverflowReceipt(
                    memory_id=memory.id,
                    space_id=space.id,
                    space_name=space.name,
                    index_state="pending",
                )
            )
        conn.commit()

    logger.info(
        "hot memory overflow: workspace={} space={} moved={} kept={} pinned={}",
        services.workspace_id,
        report.space_id,
        len(report.receipts),
        len(kept),
        len(pinned),
    )
    report.status = "ok"
    lifecycle.refresh_memory_md_sync(services.workspace_id)
    return report
