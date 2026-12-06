"""技能自进化：版本快照、配对回测门禁、采纳与回退。"""

from pathlib import Path

import pytest

from threadkeep.agent import skill_evolution as evo
from threadkeep.memory.database import MemoryDatabase


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    skill = tmp_path / "skills" / "demo-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: demo-skill\n---\n先读文件再改。\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def db(workspace: Path) -> MemoryDatabase:
    database = MemoryDatabase(workspace)
    database.init_schema()
    return database


def _cases() -> list[dict]:
    return [
        {
            "key": "keeps-read-first",
            "checks": [{"text": "先读文件", "must": True}],
        }
    ]


def test_capture_version_increments(db: MemoryDatabase, workspace: Path) -> None:
    with db.connect() as conn:
        first = evo.capture_version(conn, workspace=workspace, skill_name="demo-skill")
        conn.commit()
        second = evo.capture_version(
            conn, workspace=workspace, skill_name="demo-skill", content="改过的正文"
        )
        conn.commit()
        versions = evo.list_versions(conn, skill_name="demo-skill")
    assert first["version"] == 1
    assert second["version"] == 2
    assert [item["version"] for item in versions] == [2, 1]


def test_missing_skill_raises(db: MemoryDatabase, workspace: Path) -> None:
    with db.connect() as conn, pytest.raises(LookupError):
        evo.capture_version(conn, workspace=workspace, skill_name="nope")


def test_grade_answer_weights_must_checks() -> None:
    checks = (evo.EvalCheck("先读文件", must=True), evo.EvalCheck("再改"))
    score, passed = evo.grade_answer("先读文件然后动手", checks)
    assert score == pytest.approx(2 / 3)
    assert passed is False
    assert evo.grade_answer("先读文件再改", checks)[1] is True


def test_backtest_rejects_regression(db: MemoryDatabase) -> None:
    baseline = "先读文件再改。"
    candidate = "直接改文件。"
    with db.connect() as conn:
        report = evo.run_paired_backtest(
            conn,
            skill_name="demo-skill",
            cases=_cases(),
            baseline_content=baseline,
            candidate_content=candidate,
            baseline_version=1,
            candidate_version=0,
            executor=lambda content, case: content,
        )
        conn.commit()
        stored = evo.list_backtests(conn, skill_name="demo-skill")
    assert report.verdict == evo.VERDICT_REGRESSED
    assert report.accepted is False
    assert report.regressions == ["keeps-read-first"]
    assert stored[0]["verdict"] == evo.VERDICT_REGRESSED


def test_backtest_accepts_not_worse(db: MemoryDatabase) -> None:
    baseline = "先读文件再改。"
    candidate = "先读文件再改，改完跑测试。"
    with db.connect() as conn:
        report = evo.run_paired_backtest(
            conn,
            skill_name="demo-skill",
            cases=_cases(),
            baseline_content=baseline,
            candidate_content=candidate,
            executor=lambda content, case: content,
        )
        conn.commit()
    assert report.verdict == evo.VERDICT_NOT_WORSE
    assert report.accepted is True


def test_backtest_without_executor_is_unmeasured(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        report = evo.run_paired_backtest(
            conn,
            skill_name="demo-skill",
            cases=_cases(),
            baseline_content="a",
            candidate_content="b",
        )
        conn.commit()
    assert report.verdict == evo.VERDICT_UNMEASURED
    assert report.status == evo.STATUS_COMPLETED


def test_adopt_and_rollback_round_trip(db: MemoryDatabase, workspace: Path) -> None:
    baseline = (workspace / "skills" / "demo-skill" / "SKILL.md").read_text(encoding="utf-8")
    candidate = "先读文件再改。新的正文"
    with db.connect() as conn:
        first = evo.capture_version(conn, workspace=workspace, skill_name="demo-skill")
        conn.commit()
        evo.run_paired_backtest(
            conn,
            skill_name="demo-skill",
            cases=_cases(),
            baseline_content=baseline,
            candidate_content=candidate,
            baseline_version=first["version"],
            executor=lambda content, case: content,
        )
        conn.commit()
        adopted = evo.adopt_skill(
            conn,
            workspace_root=workspace,
            skill_name="demo-skill",
            content=candidate,
        )
        conn.commit()
    assert adopted["version"] == 2
    assert "新的正文" in (workspace / "skills" / "demo-skill" / "SKILL.md").read_text()
    with db.connect() as conn:
        rolled = evo.rollback_skill(
            conn, workspace_root=workspace, skill_name="demo-skill", version=first["version"]
        )
        conn.commit()
    assert rolled["version"] == 3
    assert "先读文件" in (workspace / "skills" / "demo-skill" / "SKILL.md").read_text()


def test_adopt_requires_passing_backtest(db: MemoryDatabase, workspace: Path) -> None:
    with db.connect() as conn:
        evo.capture_version(conn, workspace=workspace, skill_name="demo-skill")
        conn.commit()
        with pytest.raises(ValueError):
            evo.adopt_skill(
                conn,
                workspace_root=workspace,
                skill_name="demo-skill",
                content="没有回测的正文",
            )
    assert "先读文件" in (workspace / "skills" / "demo-skill" / "SKILL.md").read_text()


def test_adopt_rejects_stale_baseline(db: MemoryDatabase, workspace: Path) -> None:
    baseline = (workspace / "skills" / "demo-skill" / "SKILL.md").read_text(encoding="utf-8")
    candidate = "先读文件再改。新的正文"
    with db.connect() as conn:
        evo.capture_version(conn, workspace=workspace, skill_name="demo-skill")
        conn.commit()
        evo.run_paired_backtest(
            conn,
            skill_name="demo-skill",
            cases=_cases(),
            baseline_content=baseline,
            candidate_content=candidate,
            baseline_version=0,
            executor=lambda content, case: content,
        )
        conn.commit()
        with pytest.raises(ValueError):
            evo.adopt_skill(
                conn,
                workspace_root=workspace,
                skill_name="demo-skill",
                content=candidate,
            )


def test_skill_name_rejects_traversal(workspace: Path) -> None:
    for name in ("../outside", "..", "a/b", "C:/Windows"):
        with pytest.raises(ValueError):
            evo.skill_dir(workspace, name)


def test_adopt_rejects_invalid_skill_name(db: MemoryDatabase, workspace: Path) -> None:
    with db.connect() as conn, pytest.raises(ValueError):
        evo.adopt_skill(
            conn,
            workspace_root=workspace,
            skill_name="../outside",
            content="x",
        )


def test_skill_suggestion_dedupes(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        first = evo.record_skill_suggestion(
            conn, skill_name="demo-skill", content="候选正文", rationale="用户纠正"
        )
        conn.commit()
        second = evo.record_skill_suggestion(
            conn, skill_name="demo-skill", content="候选正文", rationale="用户纠正"
        )
        conn.commit()
    assert first["created"] is True
    assert second["created"] is False
    assert first["id"] == second["id"]
    assert first["target_kind"] == "skill"
