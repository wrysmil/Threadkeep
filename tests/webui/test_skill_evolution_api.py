"""技能进化 WebUI 接口：动作登记、版本快照、配对回测、采纳回退。"""

from pathlib import Path

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.webui import memory_api
from threadkeep.webui.memory_services import MemoryServices


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    skill = tmp_path / "skills" / "demo-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# demo\n\n先读文件再改。\n", encoding="utf-8")
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(workspace_id="default", database=database)


def test_actions_registered() -> None:
    from threadkeep.webui.memory_routes import MEMORY_ACTION_NAMES
    from threadkeep.webui.settings_routes import _MEMORY_MUTATION_PATHS, _SYSTEM_ROUTES

    for action in (
        "memory-skills",
        "memory-skill-versions",
        "memory-skill-capture",
        "memory-skill-suggest",
        "memory-skill-backtest",
        "memory-skill-adopt",
        "memory-skill-rollback",
    ):
        assert action in MEMORY_ACTION_NAMES
    assert _SYSTEM_ROUTES["/api/settings/memory/skills"] == "memory-skills"
    assert "/api/settings/memory/skills/backtest" in _MEMORY_MUTATION_PATHS


def test_list_and_capture_versions(services: MemoryServices) -> None:
    listed = memory_api.list_skills_payload(services)
    assert [item["name"] for item in listed["skills"]] == ["demo-skill"]
    assert listed["skills"][0]["version"] == 0

    captured = memory_api.capture_skill_version_payload(services, skill_name="demo-skill")
    assert captured["version"]["version"] == 1

    versions = memory_api.skill_versions_payload(services, skill_name="demo-skill")
    assert [item["version"] for item in versions["versions"]] == [1]

    with pytest.raises(LookupError):
        memory_api.capture_skill_version_payload(services, skill_name="missing")


def test_backtest_blocks_regression_and_history(services: MemoryServices) -> None:
    memory_api.capture_skill_version_payload(services, skill_name="demo-skill")
    result = memory_api.run_skill_backtest_payload(
        services,
        skill_name="demo-skill",
        cases=[
            {
                "key": "read-first",
                "checks": [{"text": "先读文件", "must": True}],
            }
        ],
        candidate="# demo\n\n直接改文件。\n",
    )
    report = result["backtest"]
    assert report["verdict"] == "regressed"
    assert report["accepted"] is False
    assert result["history"][0]["verdict"] == "regressed"


def test_backtest_accepts_candidate_from_suggestion(services: MemoryServices) -> None:
    memory_api.capture_skill_version_payload(services, skill_name="demo-skill")
    memory_api.suggest_skill_payload(
        services,
        skill_name="demo-skill",
        content="# demo\n\n先读文件再改，改完跑测试。\n",
        rationale="用户要求补测试步骤",
    )
    result = memory_api.run_skill_backtest_payload(
        services,
        skill_name="demo-skill",
        cases=[
            {"key": "read-first", "checks": [{"text": "先读文件", "must": True}]},
            {"key": "run-tests", "checks": [{"text": "跑测试"}]},
        ],
    )
    assert result["backtest"]["verdict"] == "not-worse"
    assert result["backtest"]["accepted"] is True


def test_backtest_requires_cases(services: MemoryServices) -> None:
    with pytest.raises(ValueError):
        memory_api.run_skill_backtest_payload(
            services, skill_name="demo-skill", cases=[{"key": "x", "checks": []}]
        )


def test_adopt_and_rollback(services: MemoryServices) -> None:
    memory_api.capture_skill_version_payload(services, skill_name="demo-skill")
    candidate = "# demo\n\n先读文件再改，新正文。\n"
    memory_api.run_skill_backtest_payload(
        services,
        skill_name="demo-skill",
        cases=[{"key": "read-first", "checks": [{"text": "先读文件", "must": True}]}],
        candidate=candidate,
    )
    adopted = memory_api.adopt_skill_payload(
        services, skill_name="demo-skill", content=candidate
    )
    assert adopted["version"]["version"] == 2
    skill_md = services.database.workspace / "skills" / "demo-skill" / "SKILL.md"
    assert "新正文" in skill_md.read_text(encoding="utf-8")

    rolled = memory_api.rollback_skill_payload(
        services, skill_name="demo-skill", version=1
    )
    assert rolled["version"]["version"] == 3
    assert "先读文件" in skill_md.read_text(encoding="utf-8")


def test_adopt_without_backtest_is_rejected(services: MemoryServices) -> None:
    memory_api.capture_skill_version_payload(services, skill_name="demo-skill")
    with pytest.raises(memory_api.WebUIMemoryError) as exc:
        memory_api.adopt_skill_payload(
            services, skill_name="demo-skill", content="# demo\n\n未回测。\n"
        )
    assert exc.value.status == 409


def test_adopt_rejects_regressed_candidate(services: MemoryServices) -> None:
    memory_api.capture_skill_version_payload(services, skill_name="demo-skill")
    candidate = "# demo\n\n直接改文件。\n"
    report = memory_api.run_skill_backtest_payload(
        services,
        skill_name="demo-skill",
        cases=[{"key": "read-first", "checks": [{"text": "先读文件", "must": True}]}],
        candidate=candidate,
    )["backtest"]
    assert report["verdict"] == "regressed"
    with pytest.raises(memory_api.WebUIMemoryError) as exc:
        memory_api.adopt_skill_payload(services, skill_name="demo-skill", content=candidate)
    assert exc.value.status == 409


def test_accept_skill_suggestion_writes_skill(services: MemoryServices) -> None:
    from threadkeep.memory import reviews

    memory_api.capture_skill_version_payload(services, skill_name="demo-skill")
    content = "# demo\n\n先读文件再改。采纳后的正文。\n"
    memory_api.run_skill_backtest_payload(
        services,
        skill_name="demo-skill",
        cases=[{"key": "read-first", "checks": [{"text": "先读文件", "must": True}]}],
        candidate=content,
    )
    suggestion = memory_api.suggest_skill_payload(
        services, skill_name="demo-skill", content=content
    )["suggestion"]
    result = reviews.accept_suggestion(services, suggestion["id"])
    assert result["document_id"].startswith("demo-skill@v")
    skill_md = services.database.workspace / "skills" / "demo-skill" / "SKILL.md"
    assert "采纳后的正文" in skill_md.read_text(encoding="utf-8")


def test_dispatch_routes_skill_actions(services: MemoryServices) -> None:
    from functools import partial

    from threadkeep.webui.memory_routes import MemorySettingsHandler, MemorySettingsOperations
    from threadkeep.webui.settings_routes import SettingsRequest

    operations = MemorySettingsOperations(
        list_memories=partial(memory_api.list_memories_payload, services),
        search_memories=partial(memory_api.search_memories_payload, services),
        fetch_memory=partial(memory_api.fetch_memory_payload, services),
        list_episodes=partial(memory_api.list_episodes_payload, services),
        fetch_episode=partial(memory_api.fetch_episode_payload, services),
        fetch_scratchpad=partial(memory_api.scratchpad_payload, services),
        fetch_stats=partial(memory_api.stats_payload, services),
        create_memory=partial(memory_api.create_memory, services),
        update_memory=partial(memory_api.update_memory, services),
        delete_memory=partial(memory_api.delete_memory, services),
        update_episode=partial(memory_api.update_episode, services),
        delete_episode=partial(memory_api.delete_episode, services),
        save_scratchpad=partial(memory_api.save_scratchpad, services),
        reindex_vector=partial(memory_api.reindex_vector, services),
        sync_vector=partial(memory_api.sync_vector, services),
        refresh_memory_md=partial(memory_api.refresh_memory_md, services),
        get_memory_md_content=partial(memory_api.get_memory_md_content, services),
        list_skills=lambda: memory_api.list_skills_payload(services),
        capture_skill_version=lambda **kwargs: memory_api.capture_skill_version_payload(
            services, **kwargs
        ),
        suggest_skill=lambda **kwargs: memory_api.suggest_skill_payload(services, **kwargs),
        run_skill_backtest=lambda **kwargs: memory_api.run_skill_backtest_payload(
            services, **kwargs
        ),
    )
    handler = MemorySettingsHandler(operations)

    listed = handler.handle("memory-skills", SettingsRequest(query={}, payload={}))
    assert listed.status == 200
    assert listed.payload["skills"][0]["name"] == "demo-skill"

    captured = handler.handle(
        "memory-skill-capture", SettingsRequest(query={"name": ["demo-skill"]}, payload={})
    )
    assert captured.status == 200
    assert captured.payload["version"]["version"] == 1

    missing = handler.handle("memory-skill-capture", SettingsRequest(query={}, payload={}))
    assert missing.status == 400

    bad_version = handler.handle(
        "memory-skill-rollback",
        SettingsRequest(query={"name": ["demo-skill"]}, payload={"version": 0}),
    )
    assert bad_version.status == 400

    traversal = handler.handle(
        "memory-skill-capture",
        SettingsRequest(query={"name": ["../outside"]}, payload={}),
    )
    assert traversal.status == 400

    missing_skill = handler.handle(
        "memory-skill-capture",
        SettingsRequest(query={"name": ["missing-skill"]}, payload={}),
    )
    assert missing_skill.status == 404
