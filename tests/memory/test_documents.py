"""项目档案：版本、归档、检索与导出。"""

from pathlib import Path

import pytest

from threadkeep.memory import documents as repo
from threadkeep.memory.database import MemoryDatabase


@pytest.fixture
def db(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def test_create_document_records_first_version(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        document = repo.create_document(
            conn,
            workspace_id="default",
            title="记忆空间设计",
            body="正文",
            summary="摘要",
            tags=["设计", "记忆"],
        )
        conn.commit()
        versions = repo.list_versions(conn, document.id)

    assert document.version == 1
    assert document.status == "active"
    assert [item.version for item in versions] == [1]
    assert versions[0].author == "manual"


def test_update_requires_matching_version(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        document = repo.create_document(conn, workspace_id="default", title="标题")
        conn.commit()
        updated = repo.update_document(
            conn, document.id, expected_version=1, body="新正文"
        )
        conn.commit()
        with pytest.raises(ValueError, match="版本已变化"):
            repo.update_document(conn, document.id, expected_version=1, body="再次")
    assert updated.version == 2
    assert updated.body == "新正文"


def test_update_rejects_archived_document(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        document = repo.create_document(conn, workspace_id="default", title="标题")
        conn.commit()
        repo.archive_document(conn, document.id, expected_version=1)
        conn.commit()
        with pytest.raises(ValueError, match="已归档"):
            repo.update_document(conn, document.id, expected_version=2, body="x")


def test_archive_and_restore_bump_version_and_keep_versions(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        document = repo.create_document(conn, workspace_id="default", title="标题")
        conn.commit()
        archived = repo.archive_document(conn, document.id, expected_version=1)
        conn.commit()
        assert archived.status == "archived"
        assert archived.archived_at
        restored = repo.restore_document(conn, document.id, expected_version=2)
        conn.commit()
        versions = repo.list_versions(conn, document.id)

    assert restored.status == "active"
    assert restored.version == 3
    assert [item.note for item in versions] == ["恢复", "归档", "创建"]


def test_search_matches_body_and_hides_archived(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        keep = repo.create_document(
            conn, workspace_id="default", title="甲", body="向量索引使用 sqlite-vec"
        )
        hidden = repo.create_document(
            conn, workspace_id="other", title="乙", body="向量索引使用 sqlite-vec"
        )
        conn.commit()
        repo.archive_document(conn, hidden.id, expected_version=1)
        conn.commit()
        hits = repo.search_documents(conn, query="sqlite-vec", workspace_id="other")

    assert [item.id for item in hits] == []
    assert keep.id != hidden.id


def test_markdown_export_contains_metadata(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        document = repo.create_document(
            conn, workspace_id="default", title="导出", body="正文", tags=["x"]
        )
        conn.commit()
    text = repo.markdown_export(document)
    assert text.startswith("# 导出")
    assert f"- 档案：{document.id}" in text
    assert "- 版本：v1" in text
