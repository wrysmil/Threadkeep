from pathlib import Path

import pytest

from nanobot.memory.project_documents import ProjectDocumentError, ProjectDocumentService


def make_service(tmp_path: Path) -> ProjectDocumentService:
    return ProjectDocumentService(
        tmp_path,
        lambda: [{"id": "project-a", "name": "Project A"}, {"id": "project-b", "name": "Project B"}],
    )


def test_create_detail_list_and_search_returns_bounded_snippet(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(
        workspace_id="project-a",
        request_id="req-1",
        title="Gateway notes",
        description="deployment",
        content="first line\nThe gateway starts before the WebUI.\nlast line\n",
    )

    document = created["document"]
    assert created["outcome"] == "created"
    assert document["revision"] == 1
    assert service.detail(workspace_id="project-a", id=document["id"])["document"]["content"].startswith("first")
    assert service.list(workspace_id="project-a")["items"][0]["title"] == "Gateway notes"
    result = service.search(workspace_id="project-a", query="gateway webui")
    assert result["items"][0]["status"] == "active"
    assert "starts" in result["items"][0]["snippet"]
    assert "content" not in result["items"][0]


def test_workspace_isolation_and_project_required(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(workspace_id="project-a", request_id="req-a", title="A", content="only A")
    assert service.list(workspace_id="project-b")["items"] == []
    with pytest.raises(ProjectDocumentError) as error:
        service.detail(workspace_id="project-b", id=created["document"]["id"])
    assert error.value.code == "DOCUMENT_NOT_FOUND"
    with pytest.raises(ProjectDocumentError) as error:
        service.list(workspace_id="default")
    assert error.value.code == "PROJECT_REQUIRED"


def test_revision_conflict_duplicate_and_idempotent_retry(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(workspace_id="project-a", request_id="create-1", title="A", content="one")
    doc_id = created["document"]["id"]
    replay = service.create(workspace_id="project-a", request_id="create-1", title="A", content="one")
    assert replay == created
    with pytest.raises(ProjectDocumentError) as error:
        service.create(workspace_id="project-a", request_id="create-2", title="B", content="one")
    assert error.value.code == "DOCUMENT_DUPLICATE"
    updated = service.update(
        workspace_id="project-a", id=doc_id, request_id="update-1", expected_revision=1, content="two"
    )
    assert updated["document"]["revision"] == 2
    with pytest.raises(ProjectDocumentError) as error:
        service.update(workspace_id="project-a", id=doc_id, request_id="update-2", expected_revision=1, content="three")
    assert error.value.code == "REVISION_CONFLICT"
    assert service.update(workspace_id="project-a", id=doc_id, request_id="update-1", expected_revision=1, content="two") == updated


def test_archive_and_include_archived_search(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    created = service.create(workspace_id="project-a", request_id="create", title="Archive me", content="archive body")
    doc_id = created["document"]["id"]
    archived = service.archive(workspace_id="project-a", id=doc_id, request_id="archive", expected_revision=1)
    assert archived["document"]["status"] == "archived"
    assert service.search(workspace_id="project-a", query="archive")["items"] == []
    result = service.search(workspace_id="project-a", query="archive", include_archived=True, id=doc_id)
    assert result["items"][0]["status"] == "archived"
    assert service.search(workspace_id="project-a", query="archive", include_archived=False, id=doc_id)["items"] == []
    with pytest.raises(ProjectDocumentError) as error:
        service.update(workspace_id="project-a", id=doc_id, request_id="u", expected_revision=2, content="no")
    assert error.value.code == "DOCUMENT_ARCHIVED"


def test_limits_invalid_content_and_request_conflict(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    with pytest.raises(ProjectDocumentError) as error:
        service.create(workspace_id="project-a", request_id="bad", title="", content="x")
    assert error.value.code == "INVALID_INPUT"
    service.create(workspace_id="project-a", request_id="same", title="A", content="one")
    with pytest.raises(ProjectDocumentError) as error:
        service.create(workspace_id="project-a", request_id="same", title="A", content="different")
    assert error.value.code == "REQUEST_ID_CONFLICT"


def test_search_scores_all_documents_and_centers_long_snippet(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    prefix = "x" * 300
    service.create(workspace_id="project-a", request_id="one", title="one", content=f"{prefix} GATEWAY here")
    service.create(workspace_id="project-a", request_id="two", title="two", content="gateway gateway gateway")
    result = service.search(workspace_id="project-a", query="gateway")
    assert result["items"][0]["title"] == "two"
    snippet = next(item["snippet"] for item in result["items"] if item["title"] == "one")
    assert "GATEWAY" in snippet
    assert len(snippet) <= 242
    with pytest.raises(ProjectDocumentError) as error:
        service.search(workspace_id="project-a", query="one two three four five six seven eight nine")
    assert error.value.code == "INVALID_INPUT"


def test_cursor_becomes_stale_after_write_and_unchanged_update_keeps_body(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    for index in range(31):
        service.create(workspace_id="project-a", request_id=f"r-{index}", title=f"doc {index}", content=f"body {index}")
    page = service.list(workspace_id="project-a")
    assert page["nextCursor"]
    doc_id = page["items"][0]["id"]
    body_files_before = sorted((tmp_path / "memory" / "project-documents" / "bodies").iterdir())
    service.update(workspace_id="project-a", id=doc_id, request_id="same-body", expected_revision=1, title=f"{page['items'][0]['title']} changed", content=f"body {int(page['items'][0]['title'].split()[-1])}")
    body_files_after = sorted((tmp_path / "memory" / "project-documents" / "bodies").iterdir())
    assert body_files_after == body_files_before
    with pytest.raises(ProjectDocumentError) as error:
        service.list(workspace_id="project-a", cursor=page["nextCursor"])
    assert error.value.code == "CURSOR_STALE"

