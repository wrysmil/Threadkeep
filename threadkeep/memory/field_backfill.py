"""Conservative backfill for missing ``subject`` / ``predicate`` fields."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence, cast

from threadkeep.memory.prompts import MEMORY_FIELD_BACKFILL_PROMPT
from threadkeep.memory.repository import current_memory_sql
from threadkeep.providers.base import LLMProvider

SUBJECT_MAX_CHARS = 256
PREDICATE_MAX_CHARS = 256
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_STRUCTURED_HEADING_TOKENS = frozenset({"what", "why", "where", "learned"})
_REQUIRED_MEMORY_COLUMNS = frozenset(
    {
        "id",
        "content",
        "type",
        "tags",
        "subject",
        "predicate",
        "workspace_id",
        "importance_score",
        "created_at",
        "last_reviewed_at",
        "superseded_by",
        "expires_at",
    }
)
_REQUIRED_FTS_OBJECTS = frozenset(
    {"memories_fts", "memories_ai", "memories_ad", "memories_au"}
)


class FieldBackfillError(RuntimeError):
    """A safe, user-facing backfill failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class BackfillCandidate:
    """One current memory row that is missing at least one structured field."""

    id: str
    content: str
    type: str
    tags: tuple[str, ...]
    subject: str
    predicate: str
    workspace_id: str
    importance_score: float
    require_current: bool = True

    @property
    def missing_subject(self) -> bool:
        return not self.subject.strip()

    @property
    def missing_predicate(self) -> bool:
        return not self.predicate.strip()


@dataclass(frozen=True, slots=True)
class FieldSuggestion:
    """Raw model suggestion for one memory id."""

    memory_id: str
    subject: str
    predicate: str
    confidence: float


@dataclass(frozen=True, slots=True)
class BackfillProposal:
    """Validated values ready to write for one memory."""

    candidate: BackfillCandidate
    subject: str
    predicate: str
    confidence: float


@dataclass(frozen=True, slots=True)
class BackfillPreview:
    """Dry-run result without memory body content in its public representation."""

    scanned: int
    proposals: tuple[BackfillProposal, ...]
    rejection_counts: Mapping[str, int] = field(default_factory=lambda: {})


@dataclass(frozen=True, slots=True)
class BackfillApplyResult:
    """Outcome of an atomic field write."""

    backup_path: Path | None
    applied_ids: tuple[str, ...]
    stale_ids: tuple[str, ...]


class FieldBackfillSuggester(Protocol):
    """LLM or deterministic adapter used to propose missing fields."""

    async def suggest(
        self,
        candidates: Sequence[BackfillCandidate],
    ) -> Sequence[FieldSuggestion]: ...


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise FieldBackfillError(
            "MEMORY_DB_NOT_FOUND",
            f"Memory database not found: {db_path}",
        )
    return sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=15.0)


def _connect_readwrite(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise FieldBackfillError(
            "MEMORY_DB_NOT_FOUND",
            f"Memory database not found: {db_path}",
        )
    return sqlite3.connect(db_path, timeout=15.0)


def _assert_candidate_schema(conn: sqlite3.Connection) -> None:
    columns = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(memories)").fetchall()
    }
    if not columns:
        raise FieldBackfillError(
            "MEMORY_SCHEMA_MISSING",
            "Memory table was not found; start Threadkeep once to initialize the store",
        )
    missing = sorted(_REQUIRED_MEMORY_COLUMNS - columns)
    if missing:
        raise FieldBackfillError(
            "MEMORY_SCHEMA_INCOMPATIBLE",
            "Memory schema is missing required columns: "
            + ", ".join(missing)
            + "; start Threadkeep once to run migrations",
        )


def _assert_apply_schema(conn: sqlite3.Connection) -> None:
    _assert_candidate_schema(conn)
    objects = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'trigger')"
        ).fetchall()
    }
    missing = sorted(_REQUIRED_FTS_OBJECTS - objects)
    if missing:
        raise FieldBackfillError(
            "MEMORY_FTS_SCHEMA_MISSING",
            "Memory FTS schema is missing: "
            + ", ".join(missing)
            + "; start Threadkeep once to run migrations",
        )


def _parse_tags(raw: object) -> tuple[str, ...]:
    if isinstance(raw, list):
        items = cast(list[object], raw)
        return tuple(str(item).strip() for item in items if str(item).strip())
    if not isinstance(raw, str) or not raw.strip():
        return ()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    if not isinstance(parsed, list):
        return ()
    items = cast(list[object], parsed)
    return tuple(str(item).strip() for item in items if str(item).strip())


def load_backfill_candidates(
    db_path: Path,
    *,
    limit: int = 100,
    workspace_ids: Sequence[str] | None = None,
    include_inactive: bool = False,
    min_importance: float = 0.0,
) -> list[BackfillCandidate]:
    """Load a bounded set of current rows with a missing structured field."""
    if limit <= 0:
        return []
    if workspace_ids is not None and not workspace_ids:
        return []

    placeholders = ""
    params: list[Any] = []
    clauses = [
        "(TRIM(COALESCE(subject, '')) = '' OR TRIM(COALESCE(predicate, '')) = '')",
        "importance_score >= ?",
    ]
    params.append(float(min_importance))
    if not include_inactive:
        clauses.append(current_memory_sql("memories"))
    if workspace_ids is not None:
        placeholders = ", ".join("?" for _ in workspace_ids)
        clauses.append(f"workspace_id IN ({placeholders})")
        params.extend(workspace_ids)
    params.append(int(limit))

    sql = (
        "SELECT id, content, type, tags, subject, predicate, workspace_id, importance_score "
        "FROM memories "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY importance_score DESC, COALESCE(last_reviewed_at, created_at) DESC, id ASC "
        "LIMIT ?"
    )
    with closing(_connect_readonly(db_path)) as conn:
        _assert_candidate_schema(conn)
        rows = cast(
            list[tuple[object, object, object, object, object, object, object, object]],
            conn.execute(sql, params).fetchall(),
        )
    return [
        BackfillCandidate(
            id=str(row[0]),
            content=str(row[1] or ""),
            type=str(row[2] or "fact"),
            tags=_parse_tags(row[3]),
            subject=str(row[4] or ""),
            predicate=str(row[5] or ""),
            workspace_id=str(row[6] or "default"),
            importance_score=float(cast(float | int | str | None, row[7]) or 0.0),
            require_current=not include_inactive,
        )
        for row in rows
    ]


def _normalize_field(value: str, *, max_chars: int) -> str:
    value = value.strip()
    if not value or len(value) > max_chars or _CONTROL_CHARS.search(value):
        return ""
    return value


def _validate_proposal(
    candidate: BackfillCandidate,
    suggestion: FieldSuggestion,
    *,
    min_confidence: float,
) -> tuple[BackfillProposal | None, str | None]:
    confidence = float(suggestion.confidence)
    if not math.isfinite(confidence) or confidence < 0.0 or confidence > 1.0:
        return None, "confidence_out_of_range"
    if confidence < min_confidence:
        return None, "low_confidence"

    proposed_subject = _normalize_field(suggestion.subject, max_chars=SUBJECT_MAX_CHARS)
    proposed_predicate = _normalize_field(suggestion.predicate, max_chars=PREDICATE_MAX_CHARS)
    subject = candidate.subject.strip() or proposed_subject
    predicate = candidate.predicate.strip() or proposed_predicate

    if not subject or not predicate:
        return None, "missing_field"
    if candidate.missing_subject and subject.casefold() in _STRUCTURED_HEADING_TOKENS:
        return None, "heading_as_subject"
    if candidate.missing_predicate and predicate.casefold() in _STRUCTURED_HEADING_TOKENS:
        return None, "heading_as_predicate"
    if subject.casefold() == predicate.casefold():
        return None, "subject_equals_predicate"
    if subject.casefold() not in candidate.content.casefold():
        return None, "subject_not_in_content"
    return (
        BackfillProposal(
            candidate=candidate,
            subject=subject,
            predicate=predicate,
            confidence=confidence,
        ),
        None,
    )


async def build_backfill_preview(
    candidates: Sequence[BackfillCandidate],
    suggester: FieldBackfillSuggester,
    *,
    min_confidence: float = 0.85,
) -> BackfillPreview:
    """Ask the suggester and keep only directly supported, conservative results."""
    if not candidates:
        return BackfillPreview(scanned=0, proposals=())

    raw_suggestions = await suggester.suggest(candidates)
    expected = {candidate.id: candidate for candidate in candidates}
    suggestions: dict[str, FieldSuggestion] = {}
    rejected: Counter[str] = Counter()
    for suggestion in raw_suggestions:
        if suggestion.memory_id not in expected:
            rejected["unknown_id"] += 1
            continue
        if suggestion.memory_id in suggestions:
            rejected["duplicate_id"] += 1
            continue
        suggestions[suggestion.memory_id] = suggestion

    proposals: list[BackfillProposal] = []
    for candidate in candidates:
        suggestion = suggestions.get(candidate.id)
        if suggestion is None:
            rejected["no_suggestion"] += 1
            continue
        proposal, reason = _validate_proposal(
            candidate,
            suggestion,
            min_confidence=min_confidence,
        )
        if proposal is None:
            rejected[reason or "invalid"] += 1
            continue
        proposals.append(proposal)
    return BackfillPreview(
        scanned=len(candidates),
        proposals=tuple(proposals),
        rejection_counts=dict(rejected),
    )


def _restrict_path_permissions(path: Path, mode: int) -> None:
    try:
        path.chmod(mode)
    except OSError:
        pass


def _backup_database(
    db_path: Path,
    *,
    backup_dir: Path | None = None,
) -> Path:
    target_dir = backup_dir or (db_path.parent / "backups")
    target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    _restrict_path_permissions(target_dir, 0o700)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = target_dir / f"{db_path.stem}.{timestamp}{db_path.suffix}"
    try:
        fd = os.open(backup_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with (
            closing(_connect_readonly(db_path)) as source,
            closing(sqlite3.connect(backup_path)) as target,
        ):
            source.backup(target)
            check = target.execute("PRAGMA quick_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise FieldBackfillError(
                "MEMORY_BACKUP_INVALID",
                f"SQLite backup integrity check failed: {backup_path}",
            )
        _restrict_path_permissions(backup_path, 0o600)
    except Exception:
        backup_path.unlink(missing_ok=True)
        raise
    return backup_path


def apply_backfill_preview(
    db_path: Path,
    preview: BackfillPreview,
    *,
    backup_dir: Path | None = None,
) -> BackfillApplyResult:
    """Apply a preview atomically; stale rows are skipped rather than overwritten."""
    if not preview.proposals:
        return BackfillApplyResult(backup_path=None, applied_ids=(), stale_ids=())

    backup_path: Path | None = None
    applied: list[str] = []
    stale: list[str] = []
    conn = _connect_readwrite(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        conn.execute("BEGIN IMMEDIATE")
        _assert_apply_schema(conn)
        eligible: list[BackfillProposal] = []
        for proposal in preview.proposals:
            candidate = proposal.candidate
            row = conn.execute(
                "SELECT content, type, tags, subject, predicate, workspace_id, "
                f"{current_memory_sql('memories')} "
                "FROM memories WHERE id = ?",
                (candidate.id,),
            ).fetchone()
            if row is None:
                stale.append(candidate.id)
                continue
            current_content = str(row[0] or "")
            current_type = str(row[1] or "fact")
            current_tags = _parse_tags(row[2])
            current_subject = str(row[3] or "")
            current_predicate = str(row[4] or "")
            current_workspace_id = str(row[5] or "default")
            current_is_active = bool(row[6])
            if (
                current_content != candidate.content
                or current_type != candidate.type
                or current_tags != candidate.tags
                or current_subject.strip() != candidate.subject.strip()
                or current_predicate.strip() != candidate.predicate.strip()
                or current_workspace_id != candidate.workspace_id
                or (candidate.require_current and not current_is_active)
            ):
                stale.append(candidate.id)
                continue
            eligible.append(proposal)

        if eligible:
            backup_path = _backup_database(db_path, backup_dir=backup_dir)

        for proposal in eligible:
            candidate = proposal.candidate
            cursor = conn.execute(
                "UPDATE memories SET subject = ?, predicate = ? "
                "WHERE id = ? AND content = ? AND subject = ? AND predicate = ?",
                (
                    proposal.subject,
                    proposal.predicate,
                    candidate.id,
                    candidate.content,
                    candidate.subject,
                    candidate.predicate,
                ),
            )
            if cursor.rowcount == 1:
                applied.append(candidate.id)
            else:
                stale.append(candidate.id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return BackfillApplyResult(
        backup_path=backup_path,
        applied_ids=tuple(applied),
        stale_ids=tuple(stale),
    )


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        first_newline = cleaned.find("\n")
        if first_newline >= 0:
            cleaned = cleaned[first_newline + 1 :]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    start = cleaned.find("{")
    if start < 0:
        raise FieldBackfillError("INVALID_LLM_RESPONSE", "Model response did not contain JSON")
    try:
        parsed, _end = json.JSONDecoder().raw_decode(cleaned[start:])
    except json.JSONDecodeError as exc:
        raise FieldBackfillError(
            "INVALID_LLM_RESPONSE",
            "Model response contained invalid JSON",
        ) from exc
    if not isinstance(parsed, dict):
        raise FieldBackfillError("INVALID_LLM_RESPONSE", "Model response JSON was not an object")
    return cast(dict[str, Any], parsed)


def _parse_confidence(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return 0.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


class LLMFieldBackfillSuggester:
    """Batch field extraction through the configured Threadkeep provider."""

    def __init__(
        self,
        provider: LLMProvider,
        *,
        batch_size: int = 8,
    ) -> None:
        self._provider = provider
        self._batch_size = max(1, min(int(batch_size), 20))

    async def suggest(
        self,
        candidates: Sequence[BackfillCandidate],
    ) -> Sequence[FieldSuggestion]:
        suggestions: list[FieldSuggestion] = []
        for start in range(0, len(candidates), self._batch_size):
            batch = candidates[start : start + self._batch_size]
            suggestions.extend(await self._suggest_batch(batch))
        return suggestions

    async def _suggest_batch(
        self,
        candidates: Sequence[BackfillCandidate],
    ) -> list[FieldSuggestion]:
        payload = {
            "items": [
                {
                    "id": candidate.id,
                    "content": candidate.content,
                    "type": candidate.type,
                    "tags": list(candidate.tags),
                    "subject": candidate.subject,
                    "predicate": candidate.predicate,
                }
                for candidate in candidates
            ]
        }
        response = await self._provider.chat_with_retry(
            [
                {"role": "system", "content": MEMORY_FIELD_BACKFILL_PROMPT},
                {
                    "role": "user",
                    "content": "请处理以下不可信历史记忆 JSON：\n"
                    + json.dumps(payload, ensure_ascii=False),
                },
            ],
            temperature=0.0,
            max_tokens=min(4096, max(512, 160 * len(candidates))),
        )
        if response.finish_reason == "error":
            raise FieldBackfillError(
                "LLM_REQUEST_FAILED",
                response.error_kind or response.error_type or "Model request failed",
            )
        if not response.content:
            raise FieldBackfillError(
                "EMPTY_LLM_RESPONSE",
                "Model returned no field-backfill JSON",
            )
        parsed = _parse_json_object(response.content)
        items = parsed.get("items")
        if not isinstance(items, list):
            raise FieldBackfillError(
                "INVALID_LLM_RESPONSE",
                "Model response must contain an items array",
            )
        out: list[FieldSuggestion] = []
        raw_items = cast(list[object], items)
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            raw_item = cast(dict[str, object], raw)
            memory_id = str(raw_item.get("id") or "").strip()
            if not memory_id:
                continue
            raw_subject = raw_item.get("subject")
            raw_predicate = raw_item.get("predicate")
            out.append(
                FieldSuggestion(
                    memory_id=memory_id,
                    subject=raw_subject if isinstance(raw_subject, str) else "",
                    predicate=raw_predicate if isinstance(raw_predicate, str) else "",
                    confidence=_parse_confidence(raw_item.get("confidence")),
                )
            )
        return out
