"""T05 执行模式与环境依赖：限额真的生效、工具模式不混、缺依赖不假装成功。

本文件验证的是**运行时口径**，不是模型能力：

- 限额：run 级覆盖只能收紧用例限制，收敛结果必须落到 Worker 真正使用的配置上；
- 工具模式：live 模式不得使用 exec/exec_session/apply_patch，冲突在用例入库前就被拒绝；
- 环境依赖：用例声明的输入素材缺失时报错，不能用空文件假装任务成功；
- Skill：物化进 attempt workspace 的技能必须留下清单与内容哈希。

真实模型能力不在本文件结论范围内。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from threadkeep.evaluation.repository import EvaluationRepository
from threadkeep.evaluation.schemas import CaseWrite, RunCreate
from threadkeep.evaluation.services import EvaluationService, Profile

from .conftest import (
    make_case_payload,
    make_run_payload,
    make_suite_payload,
)


@pytest.fixture(autouse=True)
def _restore_global_config_path() -> Any:
    """create_attempt 会切换全局配置路径上下文；用完必须还原，别影响后续用例。"""
    from threadkeep.config import loader

    previous = loader.get_config_path()
    yield
    loader.set_config_path(previous)


@pytest.fixture
def service(
    evaluation_repository: EvaluationRepository, tmp_path: Path
) -> EvaluationService:
    return EvaluationService(
        repository=evaluation_repository,
        data_dir=tmp_path / "service",
        profiles=(
            Profile(
                id="agent-1",
                label="受控执行器",
                provider="controlled",
                model="eval-model",
                kind="agent",
                bundle={"config": {"providers": {"controlled": {"api_key": "sk-x"}}}},
            ),
        ),
    )


def _seed_case(
    repository: EvaluationRepository,
    *,
    max_iterations: int = 12,
    timeout_s: int = 120,
) -> tuple[dict[str, Any], dict[str, Any]]:
    suite = repository.create_suite(make_suite_payload())
    payload = make_case_payload(suite_id=suite["id"], name="限额收敛用例")
    payload["execution"]["max_iterations"] = max_iterations
    payload["execution"]["timeout_s"] = timeout_s
    case = repository.save_case(payload)
    return suite, case


def _run_request(
    case_ids: list[str], suite_id: str, limits: dict[str, Any]
) -> RunCreate:
    return RunCreate.model_validate(
        make_run_payload(
            case_ids,
            suite_id=suite_id,
            agent_profile_id="agent-1",
            limits=limits,
        )
    )


# ----------------------------------------------------------------- 工具模式


@pytest.mark.parametrize("tool_name", ["exec", "exec_session", "apply_patch"])
def test_live_mode_rejects_forbidden_tools(tool_name: str) -> None:
    """live 模式不得选用越权工具：拒绝发生在用例入库前，不是运行期才炸。"""
    payload = make_case_payload()
    payload["execution"]["tool_mode"] = "live"
    payload["execution"]["allowed_tools"] = ["read_file", tool_name]
    with pytest.raises(ValidationError) as excinfo:
        CaseWrite.model_validate(payload)
    assert "TOOL_NOT_ALLOWED" in str(excinfo.value)


def test_live_mode_allows_controlled_readonly_tools() -> None:
    payload = make_case_payload()
    payload["execution"]["tool_mode"] = "live"
    payload["execution"]["allowed_tools"] = ["read_file", "list_dir", "web_fetch"]
    case = CaseWrite.model_validate(payload)
    assert case.execution.tool_mode == "live"


# ----------------------------------------------------------------- 环境依赖


def test_case_dependencies_must_be_provided_by_fixtures() -> None:
    payload = make_case_payload(dependencies=["brief.md"])
    with pytest.raises(ValidationError) as excinfo:
        CaseWrite.model_validate(payload)
    assert "CASE_DEPENDENCY_MISSING" in str(excinfo.value)


def test_case_dependencies_satisfied_by_fixture_are_kept() -> None:
    payload = make_case_payload(dependencies=["input.txt"])
    case = CaseWrite.model_validate(payload)
    assert case.dependencies == ["input.txt"]


# ----------------------------------------------------------------- 限额收敛


def test_run_limits_tighten_case_limits(
    evaluation_repository: EvaluationRepository, service: EvaluationService
) -> None:
    suite, case = _seed_case(evaluation_repository, max_iterations=12, timeout_s=120)
    run = service.create_run(
        _run_request(
            [case["id"]],
            suite["id"],
            {"concurrency": 1, "max_iterations": 4, "timeout_s": 30},
        ),
        idempotency_key="limits-tighten",
        scope="local-user",
    )
    attempts = evaluation_repository.list_run_attempts(run["id"], include_snapshot=True)
    execution = attempts[0]["case_snapshot"]["execution"]
    assert execution["max_iterations"] == 4
    assert execution["timeout_s"] == 30


def test_run_limits_cannot_widen_case_limits(
    evaluation_repository: EvaluationRepository, service: EvaluationService
) -> None:
    suite, case = _seed_case(evaluation_repository, max_iterations=6, timeout_s=60)
    run = service.create_run(
        _run_request(
            [case["id"]],
            suite["id"],
            {"concurrency": 1, "max_iterations": 20, "timeout_s": 300},
        ),
        idempotency_key="limits-not-widen",
        scope="local-user",
    )
    attempts = evaluation_repository.list_run_attempts(run["id"], include_snapshot=True)
    execution = attempts[0]["case_snapshot"]["execution"]
    assert execution["max_iterations"] == 6
    assert execution["timeout_s"] == 60


def test_unset_run_limits_keep_case_limits(
    evaluation_repository: EvaluationRepository, service: EvaluationService
) -> None:
    suite, case = _seed_case(evaluation_repository, max_iterations=9, timeout_s=90)
    run = service.create_run(
        _run_request([case["id"]], suite["id"], {"concurrency": 1}),
        idempotency_key="limits-default",
        scope="local-user",
    )
    attempts = evaluation_repository.list_run_attempts(run["id"], include_snapshot=True)
    execution = attempts[0]["case_snapshot"]["execution"]
    assert execution["max_iterations"] == 9
    assert execution["timeout_s"] == 90


# ----------------------------------------------------------------- 生效限额与技能


def _fake_provider() -> Any:
    from unittest.mock import MagicMock

    from threadkeep.providers.base import GenerationSettings

    provider = MagicMock()
    provider.get_default_model.return_value = "eval-model"
    provider.generation = GenerationSettings()
    return provider


def _boot_payload(tmp_path: Path, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "boot",
        "role": "agent",
        "protocol_version": 1,
        "attempt_id": "00000000-0000-4000-8000-0000000000aa",
        "runtime_root": str(tmp_path / "runtime"),
        "workspace": str(tmp_path / "workspace"),
        "profile_bundle": {
            "config": {
                "agents": {"defaults": {"model": "eval-model", "provider": "openai"}},
            }
        },
        "case_snapshot": make_case_payload(),
    }
    payload.update(extra)
    return payload


def _team_snapshot(team_id: str = "creative") -> dict[str, Any]:
    timestamp = "2026-01-01T00:00:00+00:00"

    def profile(agent_id: str, name: str) -> dict[str, Any]:
        return {
            "id": agent_id,
            "updatedAt": timestamp,
            "prompt": f"{name} 的提示词",
            "name": name,
            "modelId": None,
            "tools": {"mode": "all", "entries": []},
            "skills": {"mode": "include", "entries": []},
            "subAgents": {"mode": "all", "entries": []},
        }

    return {
        "kind": "team",
        "id": team_id,
        "team": {
            "revision": 1,
            "definition": {
                "id": team_id,
                "revision": 1,
                "name": "创意组",
                "description": "",
                "instructions": "",
                "leaderAgentId": "leader",
                "members": [{"memberId": "writer", "agentId": "writer", "role": "写作"}],
                "limits": {},
                "archived": False,
                "createdAt": timestamp,
                "updatedAt": timestamp,
            },
            "leader": profile("leader", "领队"),
            "members": [
                {
                    "member": {"memberId": "writer", "agentId": "writer", "role": "写作"},
                    "profile": profile("writer", "写手"),
                }
            ],
        },
    }


async def test_worker_applies_tighter_run_iteration_limit(tmp_path: Path) -> None:
    """run 级限额更严时，Worker 真正使用的迭代上限必须跟着收紧。"""
    from threadkeep.evaluation.runtime_factory import create_attempt
    from threadkeep.evaluation.schemas import AgentWorkerBoot

    boot = AgentWorkerBoot.model_validate(
        _boot_payload(
            tmp_path,
            limits={"concurrency": 1, "max_iterations": 2, "timeout_s": 30},
        )
    )
    runtime = await create_attempt(boot, provider=_fake_provider())
    try:
        # pyright: ignore[reportPrivateUsage]
        assert runtime.bot._loop.max_iterations == 2
        assert runtime.capability["effective_limits"]["max_iterations"] == 2
    finally:
        await runtime.aclose()


async def test_skill_materialization_records_content_digest(tmp_path: Path) -> None:
    """技能必须真的物化到 attempt workspace，并留下内容哈希作为证据。"""
    from threadkeep.evaluation.runtime_factory import create_attempt
    from threadkeep.evaluation.schemas import AgentWorkerBoot

    content = "---\nname: demo\ndescription: 演示技能\n---\n正文\n"
    boot = AgentWorkerBoot.model_validate(
        _boot_payload(
            tmp_path,
            target={
                "kind": "skill",
                "id": "demo",
                "skill": {"name": "demo", "files": {"skills/demo/SKILL.md": content}},
            },
        )
    )
    runtime = await create_attempt(boot, provider=_fake_provider())
    try:
        skills = runtime.capability["skills"]
        assert skills["requested"] == ["demo"]
        materialized = skills["materialized"]
        assert materialized[0]["name"] == "demo"
        assert len(materialized[0]["files"][0]["sha256"]) == 64
        assert (tmp_path / "workspace" / "skills" / "demo" / "SKILL.md").is_file()
    finally:
        await runtime.aclose()


async def test_team_turn_stops_at_timeout(tmp_path: Path) -> None:
    """回合超时要真的停住：不能等回合自然结束再报成功。"""
    from threadkeep.evaluation.team_runtime import (
        IsolatedTeamRuntime,
        TeamRunRequest,
        build_frozen_team,
    )

    async def turn_runner(*, turn_index: int, prompt: str, request: TeamRunRequest) -> str:
        await asyncio.sleep(5)
        return "不该出现的结论"

    runtime = IsolatedTeamRuntime(
        request=TeamRunRequest(
            attempt_id="00000000-0000-4000-8000-0000000000bb",
            team=build_frozen_team(_team_snapshot()),
            turns=("跑一下",),
            workspace=tmp_path / "attempt",
            timeout_s=1,
        ),
        turn_runner=turn_runner,
    )
    outcome = await runtime.execute()
    assert outcome.status == "timed_out"
    assert outcome.errors[0]["code"] == "TEAM_TURN_TIMEOUT"


async def test_missing_required_input_fails_at_setup(tmp_path: Path) -> None:
    """故意缺输入的用例必须在 setup 阶段报缺，不能用空文件假装任务成功。"""
    from threadkeep.evaluation.runtime_factory import create_attempt
    from threadkeep.evaluation.schemas import AgentWorkerBoot

    case_payload = make_case_payload(required_inputs=["data/missing.csv"])
    boot = AgentWorkerBoot.model_validate(_boot_payload(tmp_path, case_snapshot=case_payload))
    with pytest.raises(ValueError) as excinfo:
        await create_attempt(boot, provider=_fake_provider())
    assert "CASE_INPUT_MISSING" in str(excinfo.value)


def test_session_checkpoint_path_fits_windows_limit() -> None:
    """Windows 传统 MAX_PATH=260：长数据目录下会话 checkpoint 仍必须写得进去。

    这条回归用例锁定真实故障：数据目录较深时，base64(完整 UUID) 命名让
    checkpoint 临时文件长度达到 276，写盘直接 FileNotFoundError。
    """
    import base64
    import os
    from pathlib import PureWindowsPath

    from threadkeep.evaluation.runtime_factory import (
        attempt_paths,
        compact_session_key,
    )

    attempt_id = "4d75f38c-0aac-4e10-ab80-cd792d8d2175"
    # 140 字符左右的目录在真实 Windows 用户目录里很常见（用户名 + 多级工作区）。
    windows_base = PureWindowsPath("D:/" + "x" * 135)
    # attempt_paths 只接受绝对路径，而 "D:/..." 在 POSIX 下不算绝对路径，
    # "/" + ... 在 Windows 下同样不算（缺盘符）。两种平台各用等长的本地绝对
    # 路径跑同一套字符数断言：分隔符数量一致，推导出的路径长度逐字符相同。
    long_base = ("D:/" + "x" * 135) if os.name == "nt" else ("/" + "x" * 137)
    assert len(str(windows_base)) == len(long_base) == 138
    paths = attempt_paths(
        attempt_id=attempt_id,
        runtime_root=long_base + "/runs/" + attempt_id + "/runtime",
        workspace=long_base + "/runs/" + attempt_id + "/workspace",
    )
    key = compact_session_key(attempt_id)
    assert len(key) <= 21
    encoded = base64.urlsafe_b64encode(key.encode("utf-8")).decode("ascii")
    suffix = f".checkpoint.json.{'0' * 16}.tmp"
    checkpoint = paths.sessions_root / ("0" * 32) / f".{encoded}{suffix}"

    # 旧命名（完整 UUID + sessions 目录 + 56 字符 base64）在同样目录下会顶穿上限；
    # 新命名必须落回 260 以内，否则长路径回归会以 FileNotFoundError 重现。
    legacy_encoded = base64.urlsafe_b64encode(
        f"eval:{attempt_id}".encode("utf-8")
    ).decode("ascii")
    legacy = (
        paths.sessions_root.parent
        / "sessions"
        / ("0" * 32)
        / f".{legacy_encoded}{suffix}"
    )
    assert len(str(legacy)) > 260, len(str(legacy))
    assert len(str(checkpoint)) <= 260, len(str(checkpoint))

    # 再用 Windows 语义复核一遍同一套命名，确保上面的字符数结论对真 Windows 成立。
    windows_sessions_root = windows_base / "runs" / "s"
    windows_checkpoint = windows_sessions_root / ("0" * 32) / f".{encoded}{suffix}"
    windows_legacy = (
        windows_sessions_root.parent / "sessions" / ("0" * 32) / f".{legacy_encoded}{suffix}"
    )
    assert len(str(windows_legacy)) > 260, len(str(windows_legacy))
    assert len(str(windows_checkpoint)) <= 260, len(str(windows_checkpoint))
