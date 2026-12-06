"""Memory maintenance CLI smoke tests."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from threadkeep.cli import commands
from threadkeep.cli import memory as memory_cli
from threadkeep.config.loader import load_config
from threadkeep.memory.database import MemoryDatabase


def test_memory_backfill_fields_returns_zero_for_empty_current_store(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    db_path = workspace / "memory" / "state.db"
    MemoryDatabase(workspace).ensure_schema()
    config = load_config(tmp_path / "config.json")
    config.agents.defaults.workspace = str(workspace)
    monkeypatch.setattr("threadkeep.cli.memory._load_runtime_config", lambda **_kwargs: config)

    result = CliRunner().invoke(
        commands.app,
        ["memory", "backfill-fields", "--db", str(db_path), "--json"],
    )

    assert result.exit_code == 0, result.output
    assert '"scanned": 0' in result.output
    assert '"applied": 0' in result.output


def test_memory_backfill_fields_defaults_to_current_workspace(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    db_path = workspace / "memory" / "state.db"
    MemoryDatabase(workspace).ensure_schema()
    workspace_id = "a" * 32
    marker = workspace / ".threadkeep" / "workspace-id"
    marker.parent.mkdir(parents=True)
    marker.write_text(workspace_id + "\n", encoding="ascii")
    config = load_config(tmp_path / "config.json")
    config.agents.defaults.workspace = str(workspace)
    monkeypatch.setattr("threadkeep.cli.memory._load_runtime_config", lambda **_kwargs: config)
    captured: dict[str, object] = {}

    def fake_load(*_args, **kwargs):
        captured["workspace_ids"] = kwargs["workspace_ids"]
        return []

    monkeypatch.setattr(memory_cli, "load_backfill_candidates", fake_load)

    result = CliRunner().invoke(
        commands.app,
        ["memory", "backfill-fields", "--db", str(db_path), "--json"],
    )

    assert result.exit_code == 0, result.output
    assert captured["workspace_ids"] == ("default", workspace_id)
    assert f'"workspaces": ["default", "{workspace_id}"]' in result.output


def test_memory_backfill_fields_all_workspaces_is_explicit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    db_path = workspace / "memory" / "state.db"
    MemoryDatabase(workspace).ensure_schema()
    config = load_config(tmp_path / "config.json")
    config.agents.defaults.workspace = str(workspace)
    monkeypatch.setattr("threadkeep.cli.memory._load_runtime_config", lambda **_kwargs: config)
    captured: dict[str, object] = {}

    def fake_load(*_args, **kwargs):
        captured["workspace_ids"] = kwargs["workspace_ids"]
        return []

    monkeypatch.setattr(memory_cli, "load_backfill_candidates", fake_load)

    result = CliRunner().invoke(
        commands.app,
        [
            "memory",
            "backfill-fields",
            "--db",
            str(db_path),
            "--all-workspaces",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured["workspace_ids"] is None
    assert '"workspaces": "all"' in result.output
