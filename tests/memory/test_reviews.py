"""复盘建议：去重、采纳落库与拒绝。"""

from pathlib import Path

import pytest

from threadkeep.memory import reviews as repo
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.lifecycle import MemoryLifecycle
from threadkeep.webui.memory_services import MemoryServices


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    MemoryLifecycle._instances.clear()
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    services = MemoryServices(workspace_id="default", database=database)
    yield services
    MemoryLifecycle._instances.clear()


def _record(services: MemoryServices, **kwargs):
    with services.database.connect() as conn:
        suggestion, created = repo.record_suggestion(
            conn,
            workspace_id="default",
            review_kind=repo.REVIEW_MEMORY,
            target_kind=kwargs.pop("target_kind", repo.TARGET_HOT_MEMORY),
            title="建议",
            content="长期规则：提交前跑一遍测试",
            **kwargs,
        )
        conn.commit()
    return suggestion, created


def test_record_suggestion_dedupes_by_key(services: MemoryServices) -> None:
    first, created_first = _record(services, dedupe_parts=("a",))
    second, created_second = _record(services, dedupe_parts=("a",))
    assert created_first is True
    assert created_second is False
    assert first.id == second.id


def test_run_memory_review_records_document_and_rule(services: MemoryServices) -> None:
    created = repo.run_memory_review(
        services,
        session_id="s1",
        turn_id="t1",
        evidence={
            "decisions": ["记忆空间与热记忆分层"],
            "corrections": ["不要自动改技能文件"],
        },
    )
    kinds = sorted(item["target_kind"] for item in created)
    assert kinds == ["document", "hot_memory"]
    again = repo.run_memory_review(
        services,
        session_id="s1",
        turn_id="t1",
        evidence={
            "decisions": ["记忆空间与热记忆分层"],
            "corrections": ["不要自动改技能文件"],
        },
    )
    assert again == []


def test_accept_hot_memory_suggestion_writes_memory(services: MemoryServices) -> None:
    suggestion, _ = _record(services)
    result = repo.accept_suggestion(services, suggestion.id)
    assert result["memory_id"]
    with services.database.connect() as conn:
        row = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (result["memory_id"],)
        ).fetchone()
        stored = repo.get_suggestion(conn, suggestion.id)
    assert row["content"] == "长期规则：提交前跑一遍测试"
    assert row["space_id"] == ""
    assert stored is not None and stored.status == repo.STATUS_ACCEPTED
    derived = (services.database.workspace / "memory" / "MEMORY.md").read_text(
        encoding="utf-8"
    )
    assert "提交前跑一遍测试" in derived


def test_accept_document_suggestion_creates_document(services: MemoryServices) -> None:
    suggestion, _ = _record(services, target_kind=repo.TARGET_DOCUMENT)
    result = repo.accept_suggestion(services, suggestion.id)
    assert result["document_id"].startswith("doc-")
    with services.database.connect() as conn:
        document = repo._apply_document  # noqa: F841 - 只为确认可导入
        from threadkeep.memory.documents import get_document

        stored = get_document(conn, result["document_id"])
    assert stored is not None
    assert "长期规则" in stored.body
    assert stored.source_session_id == ""


def test_accept_space_suggestion_uses_default_space(services: MemoryServices) -> None:
    suggestion, _ = _record(services, target_kind=repo.TARGET_SPACE)
    result = repo.accept_suggestion(services, suggestion.id)
    with services.database.connect() as conn:
        row = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (result["memory_id"],)
        ).fetchone()
    assert row["space_id"] == "space-default:default"


def test_accept_document_suggestion_keeps_existing_body(services: MemoryServices) -> None:
    from threadkeep.memory.documents import create_document, get_document

    content = "长期规则：提交前跑一遍测试"
    with services.database.connect() as conn:
        document = create_document(
            conn,
            workspace_id="default",
            title="项目档案",
            body=f"A\n\n{content}",
        )
        suggestion, _ = repo.record_suggestion(
            conn,
            workspace_id="default",
            review_kind=repo.REVIEW_MEMORY,
            target_kind=repo.TARGET_DOCUMENT,
            title="建议",
            content=content,
            target_document_id=document.id,
            dedupe_parts=("existing-body",),
        )
        conn.commit()
    result = repo.accept_suggestion(services, suggestion.id)
    with services.database.connect() as conn:
        stored = get_document(conn, result["document_id"])
    assert stored is not None
    assert stored.body.startswith("A")
    assert stored.body.count(content) == 1


def test_accept_suggestion_rejects_other_workspace(services: MemoryServices) -> None:
    suggestion, _ = _record(services)
    other = MemoryServices(workspace_id="ws-b", database=services.database)
    with pytest.raises(LookupError):
        repo.accept_suggestion(other, suggestion.id)


def test_accept_document_suggestion_rejects_cross_workspace_target(
    services: MemoryServices,
) -> None:
    from threadkeep.memory.documents import create_document

    with services.database.connect() as conn:
        document = create_document(conn, workspace_id="default", title="跨区档案")
        suggestion, _ = repo.record_suggestion(
            conn,
            workspace_id="ws-b",
            review_kind=repo.REVIEW_MEMORY,
            target_kind=repo.TARGET_DOCUMENT,
            title="建议",
            content="跨区内容",
            target_document_id=document.id,
            dedupe_parts=("cross-workspace-doc",),
        )
        conn.commit()
    other = MemoryServices(workspace_id="ws-b", database=services.database)
    with pytest.raises(LookupError):
        repo.accept_suggestion(other, suggestion.id)


def test_reject_marks_status_and_keeps_evidence(services: MemoryServices) -> None:
    suggestion, _ = _record(services)
    repo.reject_suggestion(services, suggestion.id, reason="不需要")
    with services.database.connect() as conn:
        stored = repo.get_suggestion(conn, suggestion.id)
    assert stored is not None
    assert stored.status == repo.STATUS_REJECTED
    assert stored.evidence["reject_reason"] == "不需要"


def test_accept_twice_is_rejected(services: MemoryServices) -> None:
    suggestion, _ = _record(services)
    repo.accept_suggestion(services, suggestion.id)
    with pytest.raises(ValueError, match="已处理"):
        repo.accept_suggestion(services, suggestion.id)
