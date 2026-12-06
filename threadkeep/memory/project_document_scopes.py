"""Resolve the same registered project identities for tool and gateway callers."""

from __future__ import annotations

import re
from pathlib import Path

from threadkeep.webui.sidebar_state import read_webui_sidebar_state
from threadkeep.workspace_identity import workspace_identity_id, workspace_marker_path

_STABLE_ID = re.compile(r"[0-9a-f]{32}")


def _marker_id(marker: Path) -> str | None:
    if marker.is_symlink() or not marker.is_file():
        return None
    try:
        with marker.open(encoding="ascii") as handle:
            value = handle.read(64).strip()
    except (OSError, UnicodeError):
        return None
    return value if _STABLE_ID.fullmatch(value) else None


def strict_workspace_id(project_path: str | Path) -> str | None:
    """Resolve an existing project with a persisted identity marker."""
    try:
        target = Path(project_path)
        if not target.is_absolute():
            return None
        target = target.resolve(strict=True)
        if not target.is_dir():
            return None
        marker = workspace_marker_path(target)
        if marker.parent.is_symlink() or marker.is_symlink():
            return None
        workspace_id = workspace_identity_id(target)
        if workspace_id == _marker_id(marker):
            return workspace_id
        # Re-evaluate changed paths and recover when a project becomes writable.
        workspace_id = workspace_identity_id(target, refresh_cached=True)
        return workspace_id if workspace_id == _marker_id(marker) else None
    except (OSError, ValueError, RuntimeError):
        return None


def registered_project_scopes() -> list[dict[str, str]]:
    """List available projects from the server's saved sidebar entries."""
    projects: dict[str, str] = {}
    for entry in read_webui_sidebar_state()["project_entries"]:
        path = entry["path"]
        workspace_id = strict_workspace_id(path)
        if workspace_id is not None:
            projects.setdefault(workspace_id, entry["name"] or Path(path).name)
    return [{"id": workspace_id, "name": name} for workspace_id, name in projects.items()]


def registered_project_id(project_path: str) -> str | None:
    """Resolve the submitted project path only if it is still registered."""
    try:
        path = Path(project_path)
        if not path.is_absolute():
            return None
        target = path.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        return None
    for entry in read_webui_sidebar_state()["project_entries"]:
        entry_path = Path(entry["path"])
        if not entry_path.is_absolute():
            continue
        try:
            if entry_path.resolve(strict=True) != target:
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        return strict_workspace_id(target)
    return None
