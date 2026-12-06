"""Memory maintenance commands."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from pathlib import Path

import typer

from threadkeep.cli.runtime_config import _load_runtime_config
from threadkeep.memory.field_backfill import (
    BackfillPreview,
    FieldBackfillError,
    LLMFieldBackfillSuggester,
    apply_backfill_preview,
    build_backfill_preview,
    load_backfill_candidates,
)
from threadkeep.memory.provenance import (
    GLOBAL_MEMORY_WORKSPACE_ID,
    memory_visibility_ids,
)
from threadkeep.workspace_identity import workspace_marker_path

memory_app = typer.Typer(help="Inspect and repair the memory store")
_WORKSPACE_ID_RE = re.compile(r"[0-9a-f]{32}")


def _default_memory_workspace_ids(workspace_path: Path) -> tuple[str, ...]:
    """Resolve the current workspace without creating an identity marker."""
    marker = workspace_marker_path(workspace_path)
    if marker.is_symlink() or not marker.is_file():
        return (GLOBAL_MEMORY_WORKSPACE_ID,)
    try:
        workspace_id = marker.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return (GLOBAL_MEMORY_WORKSPACE_ID,)
    if not _WORKSPACE_ID_RE.fullmatch(workspace_id):
        return (GLOBAL_MEMORY_WORKSPACE_ID,)
    return memory_visibility_ids(workspace_id)


def _preview_payload(preview: BackfillPreview) -> dict[str, object]:
    return {
        "scanned": preview.scanned,
        "proposed": len(preview.proposals),
        "rejected": dict(preview.rejection_counts),
        "items": [
            {
                "id": proposal.candidate.id,
                "subject": proposal.subject,
                "predicate": proposal.predicate,
                "confidence": round(proposal.confidence, 4),
            }
            for proposal in preview.proposals
        ],
    }


@memory_app.command("backfill-fields")
def backfill_fields(
    config: str | None = typer.Option(None, "--config", "-c", help="Path to config file"),
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    db: str | None = typer.Option(None, "--db", help="Explicit path to memory/state.db"),
    apply: bool = typer.Option(
        False,
        "--apply",
        help=(
            "Write validated fields after creating a SQLite backup. Without this, "
            "the preview still sends candidate bodies to the configured provider."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON"),
    limit: int = typer.Option(100, "--limit", min=1, max=500),
    batch_size: int = typer.Option(8, "--batch-size", min=1, max=20),
    min_confidence: float = typer.Option(0.85, "--min-confidence", min=0.0, max=1.0),
    min_importance: float = typer.Option(0.0, "--min-importance", min=0.0, max=1.0),
    include_inactive: bool = typer.Option(
        False,
        "--include-inactive",
        help="Also inspect superseded or expired memories.",
    ),
    workspace_id: list[str] | None = typer.Option(
        None,
        "--workspace-id",
        help="Only backfill this memory workspace id; repeat for multiple ids.",
    ),
    all_workspaces: bool = typer.Option(
        False,
        "--all-workspaces",
        help="Explicitly inspect every memory workspace in the selected database.",
    ),
    backup_dir: str | None = typer.Option(
        None,
        "--backup-dir",
        help="Directory for SQLite backups; defaults to <database directory>/backups.",
    ),
) -> None:
    """Conservatively infer missing fields; only --apply writes the database."""
    loaded = _load_runtime_config(config=config, workspace=workspace)
    db_path = (
        Path(db).expanduser().resolve()
        if db
        else loaded.workspace_path.expanduser().resolve() / "memory" / "state.db"
    )
    if all_workspaces and workspace_id:
        raise typer.BadParameter("--all-workspaces cannot be combined with --workspace-id")
    resolved_workspace_ids: tuple[str, ...] | None
    if all_workspaces:
        resolved_workspace_ids = None
    elif workspace_id:
        resolved_workspace_ids = tuple(dict.fromkeys(workspace_id))
    else:
        resolved_workspace_ids = _default_memory_workspace_ids(loaded.workspace_path)
    resolved_backup_dir = Path(backup_dir).expanduser().resolve() if backup_dir else None

    def scope_payload() -> list[str] | str:
        return "all" if resolved_workspace_ids is None else list(resolved_workspace_ids)

    try:
        candidates = load_backfill_candidates(
            db_path,
            limit=limit,
            workspace_ids=resolved_workspace_ids,
            include_inactive=include_inactive,
            min_importance=min_importance,
        )
        if not candidates:
            payload = {
                "db": str(db_path),
                "workspaces": scope_payload(),
                "scanned": 0,
                "provider_inputs": 0,
                "proposed": 0,
                "applied": 0,
            }
            if json_output:
                typer.echo(json.dumps(payload, ensure_ascii=False))
            else:
                typer.echo(f"Database: {db_path}")
                typer.echo("No current memories need field backfill.")
            return

        from threadkeep.providers.factory import make_provider

        preview = asyncio.run(
            build_backfill_preview(
                candidates,
                LLMFieldBackfillSuggester(provider=make_provider(loaded), batch_size=batch_size),
                min_confidence=min_confidence,
            )
        )
        payload = _preview_payload(preview)
        payload["db"] = str(db_path)
        payload["workspaces"] = scope_payload()
        payload["provider_inputs"] = len(candidates)
        if apply:
            result = apply_backfill_preview(db_path, preview, backup_dir=resolved_backup_dir)
            payload.update(
                {
                    "applied": len(result.applied_ids),
                    "stale": len(result.stale_ids),
                    "backup": str(result.backup_path) if result.backup_path else None,
                }
            )
        else:
            payload["applied"] = 0

        if json_output:
            typer.echo(json.dumps(payload, ensure_ascii=False))
            return

        typer.echo(f"Database: {db_path}")
        for proposal in preview.proposals:
            typer.echo(
                f"- {proposal.candidate.id}: subject={proposal.subject!r} "
                f"predicate={proposal.predicate!r} "
                f"confidence={round(proposal.confidence, 4)}"
            )
        typer.echo(
            f"Scanned {preview.scanned}; proposed {len(preview.proposals)}; "
            f"rejected {sum(preview.rejection_counts.values())}."
        )
        if apply:
            typer.echo(
                f"Applied {payload['applied']}; stale {payload['stale']}; "
                f"backup {payload['backup']}."
            )
        else:
            typer.echo(
                "Database was not modified. The configured provider received "
                f"{len(candidates)} memory bodies for this preview."
            )
            typer.echo("Re-run with --apply after reviewing the proposals.")
    except (FieldBackfillError, OSError, sqlite3.Error, ValueError) as exc:
        typer.echo(f"Memory field backfill failed: {exc}", err=True)
        raise typer.Exit(1) from exc
