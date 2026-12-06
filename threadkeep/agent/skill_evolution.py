"""技能自进化：版本沉淀、配对回测、人工采纳与版本回退。

设计要点（对齐 spec §6.2）：

- 技能正文仍是磁盘上的 ``SKILL.md``，数据库只保存不可变版本快照，
  便于「采纳即新版本、回退还留版本」。
- 配对回测在同一批用例上分别跑基线版本与候选版本，逐用例给分，
  候选只要没有更差就通过门禁；有任何一项下降就阻止采纳并返回差异。
- 回测执行器由调用方注入（真实运行时是 agent 执行），默认执行器
  不产生回答，因此无执行器时结论固定为 ``unmeasured``，不会被误采纳。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loguru import logger

from threadkeep.memory import reviews as review_repo

STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"

VERDICT_NOT_WORSE = "not-worse"
VERDICT_REGRESSED = "regressed"
VERDICT_UNMEASURED = "unmeasured"

MAX_VERSION_CONTENT_CHARS = 200_000
MAX_CASES = 12


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EvalCheck:
    text: str
    must: bool = False

    def to_payload(self) -> dict[str, Any]:
        return {"text": self.text, "must": self.must}

    @classmethod
    def from_payload(cls, raw: Any) -> "EvalCheck":
        if isinstance(raw, str):
            return cls(text=raw)
        if not isinstance(raw, dict):
            return cls(text="")
        text = raw.get("text")
        return cls(text=text if isinstance(text, str) else "", must=bool(raw.get("must")))


@dataclass(frozen=True)
class EvalCase:
    key: str
    prompt: str
    checks: tuple[EvalCheck, ...] = ()

    @classmethod
    def from_payload(cls, index: int, raw: dict[str, Any]) -> "EvalCase":
        key = raw.get("key")
        prompt = raw.get("prompt")
        checks_raw = raw.get("checks")
        checks: list[EvalCheck] = []
        if isinstance(checks_raw, list):
            checks = [EvalCheck.from_payload(item) for item in checks_raw]
        return cls(
            key=key if isinstance(key, str) and key else f"case-{index}",
            prompt=prompt if isinstance(prompt, str) else "",
            checks=tuple(check for check in checks if check.text),
        )


@dataclass
class CaseOutcome:
    key: str
    baseline_score: float = 0.0
    candidate_score: float = 0.0
    baseline_pass: bool = False
    candidate_pass: bool = False


@dataclass
class BacktestReport:
    id: str
    skill_name: str
    baseline_version: int
    candidate_version: int
    verdict: str
    candidate_sha256: str = ""
    status: str = STATUS_COMPLETED
    summary: str = ""
    outcomes: list[CaseOutcome] = field(default_factory=list)
    regressions: list[str] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return self.verdict == VERDICT_NOT_WORSE

    @property
    def baseline_total(self) -> float:
        if not self.outcomes:
            return 0.0
        return sum(item.baseline_score for item in self.outcomes) / len(self.outcomes)

    @property
    def candidate_total(self) -> float:
        if not self.outcomes:
            return 0.0
        return sum(item.candidate_score for item in self.outcomes) / len(self.outcomes)

    def to_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "skill_name": self.skill_name,
            "baseline_version": self.baseline_version,
            "candidate_version": self.candidate_version,
            "verdict": self.verdict,
            "status": self.status,
            "summary": self.summary,
            "accepted": self.accepted,
            "baseline_score": round(self.baseline_total, 4),
            "candidate_score": round(self.candidate_total, 4),
            "regressions": list(self.regressions),
            "cases": [
                {
                    "key": item.key,
                    "baseline_score": round(item.baseline_score, 4),
                    "candidate_score": round(item.candidate_score, 4),
                    "baseline_pass": item.baseline_pass,
                    "candidate_pass": item.candidate_pass,
                }
                for item in self.outcomes
            ],
        }


Executor = Callable[[str, EvalCase], str]


def grade_answer(answer: str, checks: Sequence[EvalCheck]) -> tuple[float, bool]:
    """按必选项权重 2、普通项权重 1 计算得分与是否全通过。"""
    if not checks:
        return 0.0, False
    total = 0
    passed = 0
    all_hit = True
    lowered = answer.lower()
    for check in checks:
        weight = 2 if check.must else 1
        total += weight
        hit = bool(check.text) and check.text.lower() in lowered
        if hit:
            passed += weight
        else:
            all_hit = False
    return passed / total, all_hit


MAX_SKILL_NAME_CHARS = 64


def validate_skill_name(skill_name: str) -> str:
    """技能名只能是单段目录名，拒绝分隔符、盘符与 ``..``。"""
    name = skill_name.strip()
    if (
        not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or ":" in name
        or len(name) > MAX_SKILL_NAME_CHARS
    ):
        raise ValueError(f"invalid skill name: {skill_name!r}")
    return name


def skill_dir(workspace: Path | str, skill_name: str) -> Path:
    """返回工作区内 ``skills/<name>`` 的绝对路径，并阻断路径穿越。"""
    name = validate_skill_name(skill_name)
    root = (Path(workspace) / "skills").resolve()
    candidate = (root / name).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"skill path escapes workspace: {skill_name!r}") from exc
    return candidate


def read_skill_content(workspace: Path | str, skill_name: str) -> str | None:
    path = skill_dir(workspace, skill_name) / "SKILL.md"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def capture_version(
    conn,
    *,
    workspace: Path | str,
    skill_name: str,
    content: str | None = None,
    workspace_id: str = "default",
    source: str = "workspace",
    note: str = "",
    workspace_root: Path | str | None = None,
) -> dict[str, Any]:
    text = content if content is not None else read_skill_content(workspace_root or workspace, skill_name)
    if text is None:
        raise LookupError(f"skill not found: {skill_name}")
    if len(text) > MAX_VERSION_CONTENT_CHARS:
        raise ValueError("技能内容过长")
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM skill_versions "
        "WHERE workspace_id = ? AND skill_name = ?",
        (workspace_id, skill_name),
    ).fetchone()
    next_version = int(row[0] or 0) + 1
    version_id = f"skv-{uuid.uuid4().hex}"
    conn.execute(
        "INSERT INTO skill_versions "
        "(id, workspace_id, skill_name, version, content, sha256, source, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            version_id,
            workspace_id,
            skill_name,
            next_version,
            text,
            _sha256(text),
            source,
            note,
            _now(),
        ),
    )
    return {
        "id": version_id,
        "workspace_id": workspace_id,
        "skill_name": skill_name,
        "version": next_version,
        "sha256": _sha256(text),
        "source": source,
        "note": note,
        "created_at": _now(),
    }


def list_versions(conn, *, skill_name: str, workspace_id: str = "default") -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, workspace_id, skill_name, version, sha256, source, note, created_at, adopted_at "
        "FROM skill_versions WHERE workspace_id = ? AND skill_name = ? ORDER BY version DESC",
        (workspace_id, skill_name),
    ).fetchall()
    return [dict(row) for row in rows]


def current_version(conn, *, skill_name: str, workspace_id: str = "default") -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, version, content, sha256 FROM skill_versions "
        "WHERE workspace_id = ? AND skill_name = ? ORDER BY version DESC LIMIT 1",
        (workspace_id, skill_name),
    ).fetchone()
    return dict(row) if row is not None else None


def run_paired_backtest(
    conn,
    *,
    skill_name: str,
    cases: Sequence[EvalCase | dict[str, Any]],
    baseline_content: str,
    candidate_content: str,
    baseline_version: int = 0,
    candidate_version: int = 0,
    executor: Executor | None = None,
    workspace_id: str = "default",
) -> BacktestReport:
    parsed_cases = [
        case if isinstance(case, EvalCase) else EvalCase.from_payload(index, case)
        for index, case in enumerate(cases)
    ][:MAX_CASES]
    run_id = f"skb-{uuid.uuid4().hex}"
    report = BacktestReport(
        id=run_id,
        skill_name=skill_name,
        baseline_version=baseline_version,
        candidate_version=candidate_version,
        verdict=VERDICT_UNMEASURED,
        candidate_sha256=_sha256(candidate_content.strip()),
    )
    if not parsed_cases or executor is None:
        report.status = STATUS_COMPLETED
        report.summary = "没有可执行用例或执行器，未产生可比较结论。"
        _store_run(conn, report, workspace_id=workspace_id)
        return report

    for case in parsed_cases:
        try:
            baseline_answer = executor(baseline_content, case)
            candidate_answer = executor(candidate_content, case)
        except Exception as exc:  # noqa: BLE001 - 执行器失败不应拖垮整轮回测
            logger.warning("skill backtest case failed: skill={} case={} err={}", skill_name, case.key, exc)
            report.status = STATUS_FAILED
            report.summary = f"用例 {case.key} 执行失败：{exc}"
            _store_run(conn, report, workspace_id=workspace_id)
            return report
        baseline_score, baseline_pass = grade_answer(baseline_answer, case.checks)
        candidate_score, candidate_pass = grade_answer(candidate_answer, case.checks)
        outcome = CaseOutcome(
            key=case.key,
            baseline_score=baseline_score,
            candidate_score=candidate_score,
            baseline_pass=baseline_pass,
            candidate_pass=candidate_pass,
        )
        report.outcomes.append(outcome)
        if candidate_score < baseline_score or (baseline_pass and not candidate_pass):
            report.regressions.append(case.key)

    if report.regressions:
        report.verdict = VERDICT_REGRESSED
        report.summary = (
            f"候选版本在 {len(report.regressions)} 个用例上更差："
            + "、".join(report.regressions)
        )
    else:
        report.verdict = VERDICT_NOT_WORSE
        report.summary = "候选版本在所有用例上均不差于基线。"
    _store_run(conn, report, workspace_id=workspace_id)
    return report


def _store_run(conn, report: BacktestReport, *, workspace_id: str) -> None:
    created_at = _now()
    conn.execute(
        "INSERT INTO skill_backtests "
        "(id, workspace_id, skill_name, baseline_version, candidate_version, candidate_sha256, status, verdict, summary, evidence, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            report.id,
            workspace_id,
            report.skill_name,
            report.baseline_version,
            report.candidate_version,
            report.candidate_sha256,
            report.status,
            report.verdict,
            report.summary,
            json.dumps(
                {"regressions": report.regressions, "cases": len(report.outcomes)},
                ensure_ascii=False,
            ),
            created_at,
        ),
    )
    for outcome in report.outcomes:
        conn.execute(
            "INSERT INTO skill_backtest_cases "
            "(id, backtest_id, case_key, prompt, checks, baseline_score, candidate_score, baseline_pass, candidate_pass, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"skc-{uuid.uuid4().hex}",
                report.id,
                outcome.key,
                "",
                "[]",
                outcome.baseline_score,
                outcome.candidate_score,
                1 if outcome.baseline_pass else 0,
                1 if outcome.candidate_pass else 0,
                created_at,
            ),
        )


def list_backtests(conn, *, skill_name: str, workspace_id: str = "default", limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, skill_name, baseline_version, candidate_version, status, verdict, summary, created_at "
        "FROM skill_backtests WHERE workspace_id = ? AND skill_name = ? "
        "ORDER BY created_at DESC LIMIT ?",
        (workspace_id, skill_name, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def require_passing_backtest(
    conn,
    *,
    workspace_id: str,
    skill_name: str,
    content: str,
) -> None:
    """采纳门禁：当前候选内容必须有一份对得上当前基线版本的 not-worse 回测。"""
    current = current_version(conn, skill_name=skill_name, workspace_id=workspace_id)
    current_number = int(current["version"]) if current is not None else 0
    row = conn.execute(
        "SELECT verdict, baseline_version FROM skill_backtests "
        "WHERE workspace_id = ? AND skill_name = ? AND candidate_sha256 = ? AND status = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (workspace_id, skill_name, _sha256(content.strip()), STATUS_COMPLETED),
    ).fetchone()
    if row is None:
        raise ValueError("候选内容没有配对回测记录，拒绝采纳")
    if row["verdict"] != VERDICT_NOT_WORSE:
        raise ValueError(f"配对回测结论为 {row['verdict']}，拒绝采纳")
    if int(row["baseline_version"] or 0) != current_number:
        raise ValueError("回测基线版本与当前技能版本不一致，请重新回测")


def adopt_skill(
    conn,
    *,
    workspace_root: Path | str,
    skill_name: str,
    content: str,
    note: str = "采纳复盘建议",
    workspace_id: str = "default",
    enforce_gate: bool = True,
) -> dict[str, Any]:
    """把候选内容写回 SKILL.md，并记录为新版本。

    ``enforce_gate`` 默认开启：没有匹配候选内容与当前基线版本的
    ``not-worse`` 回测时拒绝写入。版本回退走 ``enforce_gate=False``。
    """
    target = skill_dir(workspace_root, skill_name) / "SKILL.md"
    if not target.parent.is_dir():
        raise LookupError(f"skill not found: {skill_name}")
    if len(content) > MAX_VERSION_CONTENT_CHARS:
        raise ValueError("技能内容过长")
    if enforce_gate:
        require_passing_backtest(
            conn,
            workspace_id=workspace_id,
            skill_name=skill_name,
            content=content,
        )
    temp = target.with_name(f"{target.name}.tmp-{uuid.uuid4().hex}")
    temp.write_text(content, encoding="utf-8")
    temp.replace(target)
    version = capture_version(
        conn,
        workspace=workspace_root,
        skill_name=skill_name,
        content=content,
        workspace_id=workspace_id,
        source="review",
        note=note,
    )
    conn.execute(
        "UPDATE skill_versions SET adopted_at = ? WHERE id = ?", (_now(), version["id"])
    )
    return version


def rollback_skill(
    conn,
    *,
    workspace_root: Path | str,
    skill_name: str,
    version: int,
    workspace_id: str = "default",
) -> dict[str, Any]:
    """把 SKILL.md 恢复到指定历史版本，并留下一条回退版本记录。"""
    row = conn.execute(
        "SELECT content FROM skill_versions WHERE workspace_id = ? AND skill_name = ? AND version = ?",
        (workspace_id, skill_name, version),
    ).fetchone()
    if row is None:
        raise LookupError(f"skill version not found: {skill_name} v{version}")
    return adopt_skill(
        conn,
        workspace_root=workspace_root,
        skill_name=skill_name,
        content=row["content"],
        note=f"回退到 v{version}",
        workspace_id=workspace_id,
        enforce_gate=False,
    )


def record_skill_suggestion(
    conn,
    *,
    skill_name: str,
    content: str,
    title: str = "",
    rationale: str = "",
    confidence: float = 0.6,
    workspace_id: str = "default",
    session_id: str = "",
    turn_id: str = "",
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    suggestion, created = review_repo.record_suggestion(
        conn,
        workspace_id=workspace_id,
        review_kind=review_repo.REVIEW_SKILL,
        target_kind=review_repo.TARGET_SKILL,
        title=title or f"技能建议：{skill_name}",
        content=content,
        rationale=rationale,
        confidence=confidence,
        session_id=session_id,
        turn_id=turn_id,
        evidence=evidence or {"skill_name": skill_name},
        dedupe_parts=(skill_name, _sha256(content)),
    )
    payload = review_repo.suggestion_payload(suggestion)
    payload["created"] = created
    return payload
