from pathlib import Path

from threadkeep.memory import project_document_scopes as scopes
from threadkeep.workspace_identity import path_fallback_id, workspace_marker_path


def test_directory_contains_only_registered_existing_stable_projects(tmp_path, monkeypatch):
    monkeypatch.setattr("threadkeep.workspace_identity._registry_dir", lambda: tmp_path / "registry")
    project = tmp_path / "project"
    project.mkdir()
    missing = tmp_path / "removed"
    monkeypatch.setattr(scopes, "read_webui_sidebar_state", lambda: {
        "project_entries": [
            {"name": "Example", "path": str(project)},
            {"name": "Duplicate", "path": str(project)},
            {"name": "Missing", "path": str(missing)},
            {"name": "Relative", "path": "relative/project"},
        ],
    })

    project_id = scopes.strict_workspace_id(project)

    assert project_id == workspace_marker_path(project).read_text().strip()
    assert scopes.registered_project_scopes() == [{"id": project_id, "name": "Example"}]
    assert not missing.exists()


def test_moved_project_keeps_id_and_replaced_directory_gets_a_new_one(tmp_path, monkeypatch):
    monkeypatch.setattr("threadkeep.workspace_identity._registry_dir", lambda: tmp_path / "registry")
    original = tmp_path / "original"
    original.mkdir()
    old_id = scopes.strict_workspace_id(original)
    moved = original.rename(tmp_path / "moved")
    original.mkdir()

    assert old_id and scopes.strict_workspace_id(moved) == old_id
    assert (new_id := scopes.strict_workspace_id(original)) and new_id != old_id


def test_path_hash_and_invalid_paths_are_rejected(tmp_path, monkeypatch):
    project = tmp_path / "read_only"
    project.mkdir()
    monkeypatch.setattr(scopes, "workspace_identity_id", lambda path, **_: path_fallback_id(path))

    assert scopes.strict_workspace_id(project) is None
    assert scopes.strict_workspace_id(Path("relative")) is None
    assert scopes.strict_workspace_id("\x00") is None
    assert scopes.strict_workspace_id(tmp_path / "missing") is None


def test_recovers_after_persisting_workspace_identity_becomes_possible(tmp_path, monkeypatch):
    monkeypatch.setattr("threadkeep.workspace_identity._registry_dir", lambda: tmp_path / "registry")
    project = tmp_path / "project"
    project.mkdir()

    def deny_write(_marker, _value):
        raise PermissionError("read-only project")

    with monkeypatch.context() as isolated:
        isolated.setattr("threadkeep.workspace_identity._write_marker", deny_write)
        assert scopes.strict_workspace_id(project) is None

    assert (project_id := scopes.strict_workspace_id(project)) is not None
    assert len(project_id) == 32
