import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest

from nanobot.memory.project_document_store import ProjectDocumentStore
from nanobot.memory.project_documents import ProjectDocumentError, ProjectDocumentService


def _request(label: str) -> str:
    return str(uuid5(NAMESPACE_DNS, label))


def make_service(tmp_path: Path) -> ProjectDocumentService:
    return ProjectDocumentService(
        tmp_path,
        lambda: [
            {"id": "project-a", "name": "Project A"},
            {"id": "project-b", "name": "Project B"},
        ],
    )


def test_schema_v1_migrates_source_paths_column(tmp_path: Path) -> None:
    root = tmp_path / "memory" / "project-documents"
    root.mkdir(parents=True)
    connection = sqlite3.connect(root / "index.db")
    connection.execute(
        "CREATE TABLE project_documents (id TEXT PRIMARY KEY, workspace_id TEXT, title TEXT, description TEXT, body_key TEXT, content_hash TEXT, size_bytes INTEGER, revision INTEGER, status TEXT, created_at TEXT, updated_at TEXT, archived_at TEXT)"
    )
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()
    ProjectDocumentStore(root)
    connection = sqlite3.connect(root / "index.db")
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
    assert "source_paths" in {row[1] for row in connection.execute("PRAGMA table_info(project_documents)")}
    connection.close()


def test_v1_markdown_and_pre_upgrade_create_receipt_survive(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    published = {"workspace_id": "project-a", "request_id": str(uuid4()), "title": "Existing", "content": "v1 body"}
    created = service.create(**published)
    with service.store.connect() as conn:
        conn.execute("ALTER TABLE project_documents DROP COLUMN source_paths")
        conn.execute("PRAGMA user_version = 1")
    migrated = make_service(tmp_path)
    assert migrated.create(**published, source_paths=[])["document"]["id"] == created["document"]["id"]
    detail = migrated.detail(workspace_id="project-a", id=created["document"]["id"])["document"]
    assert detail["content"] == "v1 body"
    assert detail["sourcePaths"] == []


def test_create_detail_list_and_search_returns_bounded_snippet(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(
        workspace_id="project-a",
        request_id=_request("req-1"),
        title="Gateway notes",
        description="deployment",
        content="first line\nThe gateway starts before the WebUI.\nlast line\n",
    )

    document = created["document"]
    assert created["outcome"] == "created"
    assert document["revision"] == 1
    assert service.detail(workspace_id="project-a", id=document["id"])["document"][
        "content"
    ].startswith("first")
    assert service.list(workspace_id="project-a")["items"][0]["title"] == "Gateway notes"
    result = service.search(workspace_id="project-a", query="gateway webui")
    assert result["items"][0]["status"] == "active"
    assert "starts" in result["items"][0]["snippet"]
    assert "content" not in result["items"][0]


def test_workspace_isolation_and_project_required(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(
        workspace_id="project-a", request_id=_request("req-a"), title="A", content="only A"
    )
    assert service.list(workspace_id="project-b")["items"] == []
    with pytest.raises(ProjectDocumentError) as error:
        service.detail(workspace_id="project-b", id=created["document"]["id"])
    assert error.value.code == "DOCUMENT_NOT_FOUND"
    with pytest.raises(ProjectDocumentError) as error:
        service.list(workspace_id="default")
    assert error.value.code == "PROJECT_REQUIRED"


def test_revision_conflict_duplicate_and_idempotent_retry(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(
        workspace_id="project-a", request_id=_request("create-1"), title="A", content="one"
    )
    doc_id = created["document"]["id"]
    replay = service.create(
        workspace_id="project-a", request_id=_request("create-1"), title="A", content="one"
    )
    assert replay == created
    with pytest.raises(ProjectDocumentError) as error:
        service.create(
            workspace_id="project-a", request_id=_request("create-2"), title="B", content="one"
        )
    assert error.value.code == "DOCUMENT_DUPLICATE"
    updated = service.update(
        workspace_id="project-a",
        id=doc_id,
        request_id=_request("update-1"),
        expected_revision=1,
        content="two",
    )
    assert updated["document"]["revision"] == 2
    with pytest.raises(ProjectDocumentError) as error:
        service.update(
            workspace_id="project-a",
            id=doc_id,
            request_id=_request("update-2"),
            expected_revision=1,
            content="three",
        )
    assert error.value.code == "REVISION_CONFLICT"
    assert (
        service.update(
            workspace_id="project-a",
            id=doc_id,
            request_id=_request("update-1"),
            expected_revision=1,
            content="two",
        )
        == updated
    )


def test_archive_and_include_archived_search(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(
        workspace_id="project-a",
        request_id=_request("create"),
        title="Archive me",
        content="archive body",
    )
    doc_id = created["document"]["id"]
    archived = service.archive(
        workspace_id="project-a", id=doc_id, request_id=_request("archive"), expected_revision=1
    )
    assert archived["document"]["status"] == "archived"
    assert service.search(workspace_id="project-a", query="archive")["items"] == []
    result = service.search(
        workspace_id="project-a", query="archive", include_archived=True, id=doc_id
    )
    assert result["items"][0]["status"] == "archived"
    assert (
        service.search(
            workspace_id="project-a", query="archive", include_archived=False, id=doc_id
        )["items"]
        == []
    )
    with pytest.raises(ProjectDocumentError) as error:
        service.update(
            workspace_id="project-a",
            id=doc_id,
            request_id=_request("u"),
            expected_revision=2,
            content="no",
        )
    assert error.value.code == "DOCUMENT_ARCHIVED"


def test_limits_invalid_content_and_request_conflict(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    with pytest.raises(ProjectDocumentError) as error:
        service.create(workspace_id="project-a", request_id=_request("bad"), title="", content="x")
    assert error.value.code == "INVALID_INPUT"
    service.create(workspace_id="project-a", request_id=_request("same"), title="A", content="one")
    with pytest.raises(ProjectDocumentError) as error:
        service.create(
            workspace_id="project-a", request_id=_request("same"), title="A", content="different"
        )
    assert error.value.code == "REQUEST_ID_CONFLICT"


def test_search_scores_all_documents_and_centers_long_snippet(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    prefix = "x" * 300
    service.create(
        workspace_id="project-a",
        request_id=_request("one"),
        title="one",
        content=f"{prefix} GATEWAY here",
    )
    service.create(
        workspace_id="project-a",
        request_id=_request("two"),
        title="two",
        content="gateway gateway gateway",
    )
    result = service.search(workspace_id="project-a", query="gateway")
    assert result["items"][0]["title"] == "two"
    snippet = next(item["snippet"] for item in result["items"] if item["title"] == "one")
    assert "GATEWAY" in snippet
    assert len(snippet) <= 240
    with pytest.raises(ProjectDocumentError) as error:
        service.search(
            workspace_id="project-a", query="one two three four five six seven eight nine"
        )
    assert error.value.code == "INVALID_INPUT"


def test_cursor_becomes_stale_after_write_and_unchanged_update_keeps_body(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    for index in range(31):
        service.create(
            workspace_id="project-a",
            request_id=_request(f"r-{index}"),
            title=f"doc {index}",
            content=f"body {index}",
        )
    page = service.list(workspace_id="project-a")
    assert page["nextCursor"]
    doc_id = page["items"][0]["id"]
    body_files_before = sorted((tmp_path / "memory" / "project-documents" / "bodies").iterdir())
    service.update(
        workspace_id="project-a",
        id=doc_id,
        request_id=_request("same-body"),
        expected_revision=1,
        title=f"{page['items'][0]['title']} changed",
        content=f"body {int(page['items'][0]['title'].split()[-1])}",
    )
    body_files_after = sorted((tmp_path / "memory" / "project-documents" / "bodies").iterdir())
    assert body_files_after == body_files_before
    with pytest.raises(ProjectDocumentError) as error:
        service.list(workspace_id="project-a", cursor=page["nextCursor"])
    assert error.value.code == "CURSOR_STALE"


def test_delete_is_scoped_versioned_idempotent_and_cleans_body(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(workspace_id="project-a", request_id=str(uuid4()), title="Delete", content="remove me")
    document_id = created["document"]["id"]
    body_dir = tmp_path / "memory" / "project-documents" / "bodies"
    assert len(list(body_dir.iterdir())) == 1
    with pytest.raises(ProjectDocumentError) as error:
        service.delete(workspace_id="project-a", id=document_id, request_id="invalid", expected_revision=1)
    assert error.value.code == "INVALID_INPUT"
    with pytest.raises(ProjectDocumentError) as error:
        service.delete(workspace_id="project-b", id=document_id, request_id=str(uuid4()), expected_revision=1)
    assert error.value.code == "DOCUMENT_NOT_FOUND"
    with pytest.raises(ProjectDocumentError) as error:
        service.delete(workspace_id="project-a", id=document_id, request_id=str(uuid4()), expected_revision=2)
    assert error.value.code == "REVISION_CONFLICT"
    request_id = str(uuid4())
    deleted = service.delete(workspace_id="project-a", id=document_id, request_id=request_id, expected_revision=1)
    assert deleted["outcome"] == "deleted"
    assert deleted["id"] == document_id
    assert deleted["usage"]["activeBytes"] == 0
    assert list(body_dir.iterdir()) == []
    assert service.delete(workspace_id="project-a", id=document_id, request_id=request_id, expected_revision=1) == deleted
    with pytest.raises(ProjectDocumentError) as error:
        service.detail(workspace_id="project-a", id=document_id)
    assert error.value.code == "DOCUMENT_NOT_FOUND"


def test_source_paths_usage_archived_count_and_storage_ref(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(
        workspace_id="project-a", request_id=str(uuid4()), title="Sources", content="body",
        source_paths=["docs/guide.md", "src/main.py"],
    )
    summary = created["document"]
    assert summary["sourcePaths"] == ["docs/guide.md", "src/main.py"]
    assert summary["storageRef"].startswith("bodies/")
    detail = service.detail(workspace_id="project-a", id=summary["id"])["document"]
    assert detail["sourcePaths"] == summary["sourcePaths"]
    updated = service.update(
        workspace_id="project-a", id=summary["id"], request_id=str(uuid4()), expected_revision=1,
        source_paths=[],
    )
    assert updated["document"]["sourcePaths"] == []
    service.archive(workspace_id="project-a", id=summary["id"], request_id=str(uuid4()), expected_revision=2)
    usage = service.list(workspace_id="project-a")["usage"]
    assert usage["archivedCount"] == 1
    assert usage["activeCount"] == 0


@pytest.mark.parametrize("paths", [["/absolute.md"], ["C:/drive.md"], ["../secret"], ["a/../b"], ["bad\x00path"], ["x\npath"]])
def test_source_paths_reject_unsafe_values(tmp_path: Path, paths: list[str]) -> None:
    service = make_service(tmp_path)
    with pytest.raises(ProjectDocumentError) as error:
        service.create(workspace_id="project-a", request_id=str(uuid4()), title="Bad", content="body", source_paths=paths)
    assert error.value.code == "INVALID_INPUT"


def test_archived_document_can_be_deleted_with_current_revision(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(workspace_id="project-a", request_id=str(uuid4()), title="Archive", content="archive me")
    document_id = created["document"]["id"]
    archive_id = str(uuid4())
    service.archive(workspace_id="project-a", id=document_id, request_id=archive_id, expected_revision=1)
    with pytest.raises(ProjectDocumentError) as error:
        service.delete(workspace_id="project-a", id=document_id, request_id=archive_id, expected_revision=2)
    assert error.value.code == "REQUEST_ID_CONFLICT"
    result = service.delete(workspace_id="project-a", id=document_id, request_id=str(uuid4()), expected_revision=2)
    assert result["outcome"] == "deleted"
    assert service.list(workspace_id="project-a", status="archived")["items"] == []


def test_own_cursor_roundtrips_with_long_unicode_query(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    query = "知识" * 99
    for index in range(31):
        service.create(
            workspace_id="project-a",
            request_id=str(uuid4()),
            title=f"文档 {index}",
            description=query,
            content=f"正文 {index}",
        )
    first = service.list(workspace_id="project-a", query=query)
    last = service.list(workspace_id="project-a", query=query, cursor=first["nextCursor"])
    assert len(first["items"]) == 30 and len(last["items"]) == 1
    assert last["items"][0]["id"] not in {item["id"] for item in first["items"]}


def test_parallel_creates_share_receipt_and_quota(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("nanobot.memory.project_documents.ACTIVE_COUNT_LIMIT", 1)
    make_service(tmp_path)
    barrier = Barrier(2)
    request = str(uuid4())

    def write() -> dict:
        service = make_service(tmp_path)
        barrier.wait(timeout=5)
        return service.create(
            workspace_id="project-a", request_id=request, title="A", content="one"
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: write(), range(2)))

    assert first == second
    service = make_service(tmp_path)
    assert service.list(workspace_id="project-a")["usage"]["activeCount"] == 1
    with pytest.raises(ProjectDocumentError, match="容量"):
        service.create(workspace_id="project-a", request_id=str(uuid4()), title="B", content="two")


def test_commit_failure_keeps_old_markdown_and_clean_start_removes_orphan(
    tmp_path: Path,
) -> None:
    service = make_service(tmp_path)
    created = service.create(
        workspace_id="project-a", request_id=str(uuid4()), title="A", content="one"
    )
    document = created["document"]["id"]
    body_dir = service.store.body_dir
    with service.store.connect() as conn:
        conn.execute("""
            CREATE TRIGGER prevent_commit BEFORE INSERT ON project_document_requests
            BEGIN SELECT RAISE(ABORT, 'fixture failure'); END
        """)

    with pytest.raises((ProjectDocumentError, sqlite3.Error)):
        service.update(
            workspace_id="project-a",
            id=document,
            request_id=str(uuid4()),
            expected_revision=1,
            content="two",
        )
    reopened = make_service(tmp_path)
    assert reopened.detail(workspace_id="project-a", id=document)["document"]["content"] == "one"
    assert [path.read_text() for path in body_dir.glob("*.md")] == ["one"]


def test_reader_keeps_its_body_until_write_commit(tmp_path: Path, monkeypatch) -> None:
    service = make_service(tmp_path)
    created = service.create(workspace_id="project-a", request_id=str(uuid4()), title="A", content="old")
    document = created["document"]["id"]
    published = Event()
    write_body = service.store.write_body

    def publish(content: bytes) -> str:
        key = write_body(content)
        published.set()
        return key

    monkeypatch.setattr(service.store, "write_body", publish)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with service.store.connect() as reader:
            reader.execute("BEGIN")
            old_key = reader.execute("SELECT body_key FROM project_documents WHERE id = ?", (document,)).fetchone()[0]
            write = pool.submit(service.update, workspace_id="project-a", id=document,
                                request_id=str(uuid4()), expected_revision=1, content="new")
            assert published.wait(timeout=5)
            assert service.store.read_body(old_key) == b"old"
            assert not write.done()
        assert write.result(timeout=5)["document"]["revision"] == 2
    assert not (service.store.body_dir / old_key).exists()
    assert service.detail(workspace_id="project-a", id=document)["document"]["content"] == "new"
