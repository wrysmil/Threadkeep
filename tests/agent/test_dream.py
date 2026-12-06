"""Tests for Dream memory consolidation — build_dream_prompt and cursor management."""

import pytest

from threadkeep.agent.memory import MemoryStore
from threadkeep.config.schema import ModelPresetConfig
from threadkeep.providers.base import LLMResponse
from threadkeep.security.workspace_access import (
    bind_workspace_scope,
    default_workspace_scope,
    reset_workspace_scope,
)


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(tmp_path)
    s.write_soul("# Soul\n- Helpful")
    s.write_memory("# Memory\n- Project X active")
    return s


class TestBuildDreamPrompt:
    def test_returns_none_when_no_history(self, store):
        assert store.build_dream_prompt() is None

    def test_returns_prompt_with_history(self, store):
        store.append_history("hello")
        result = store.build_dream_prompt()
        assert result is not None
        prompt, cursor = result
        assert cursor > 0
        assert "## Conversation History" in prompt
        assert "hello" in prompt

    def test_cursor_advances_only_new_entries(self, store):
        store.append_history("first")
        r1 = store.build_dream_prompt()
        assert r1 is not None
        _, c1 = r1

        # Cursor not yet advanced — same entries are still available
        assert store.build_dream_prompt() is not None

        # Advance cursor
        store.set_last_dream_cursor(c1)
        # Now no new entries
        assert store.build_dream_prompt() is None

        # Add new entry
        store.append_history("second")
        r2 = store.build_dream_prompt()
        assert r2 is not None
        _, c2 = r2
        assert c2 > c1

    def test_prompt_includes_skill_creator_path(self, store):
        store.append_history("test")
        result = store.build_dream_prompt()
        assert result is not None
        prompt, _ = result
        assert "skill-creator" in prompt

    def test_prompt_does_not_duplicate_current_memory_file_contents(self, store):
        store.append_history("hello")
        result = store.build_dream_prompt()
        assert result is not None
        prompt, _ = result
        assert "## Current Memory Files" not in prompt
        assert "Project X active" not in prompt
        assert "Helpful" not in prompt

    def test_workspace_dream_prompt_overrides_default(self, store):
        store.dream_prompt_file.parent.mkdir(parents=True)
        store.dream_prompt_file.write_text(
            "Custom Dream prompt.",
            encoding="utf-8",
        )
        store.append_history("keep this fact")

        result = store.build_dream_prompt()

        assert result is not None
        prompt, _ = result
        assert prompt.startswith("Custom Dream prompt.")
        assert "memory consolidation engine" not in prompt
        assert "## Conversation History" in prompt
        assert "keep this fact" in prompt

    def test_workspace_dream_prompt_override_is_capped(self, store):
        store.dream_prompt_file.parent.mkdir(parents=True)
        store.dream_prompt_file.write_text("x" * 40_000, encoding="utf-8")
        store.append_history("keep this fact")

        result = store.build_dream_prompt()

        assert result is not None
        prompt, _ = result
        assert "x" * 40_000 not in prompt
        assert "... (truncated)" in prompt
        assert "## Conversation History" in prompt
        assert "keep this fact" in prompt

    def test_empty_workspace_dream_prompt_uses_default(self, store):
        store.dream_prompt_file.parent.mkdir(parents=True)
        store.dream_prompt_file.write_text("  \n", encoding="utf-8")
        store.append_history("test")

        result = store.build_dream_prompt()

        assert result is not None
        prompt, _ = result
        assert "memory consolidation engine" in prompt

    def test_truncates_long_entries_at_1000_chars(self, store):
        long_content = "x" * 2000
        store.append_history(long_content)
        result = store.build_dream_prompt()
        assert result is not None
        prompt, _ = result
        assert long_content not in prompt
        assert "x" * 1000 in prompt
        assert "x" * 1001 not in prompt

    def test_batches_oldest_unprocessed_entries_first(self, store):
        for i in range(25):
            store.append_history(f"entry-{i + 1:02d}")

        result = store.build_dream_prompt(max_entries=20)
        assert result is not None
        prompt, cursor = result

        assert cursor == 20
        assert "entry-01" in prompt
        assert "entry-20" in prompt
        assert "entry-21" not in prompt

        store.set_last_dream_cursor(cursor)
        next_result = store.build_dream_prompt(max_entries=20)
        assert next_result is not None
        next_prompt, next_cursor = next_result
        assert next_cursor == 25
        assert "entry-21" in next_prompt
        assert "entry-25" in next_prompt

    def test_skips_malformed_history_entries(self, store):
        """Dream prompt building should tolerate externally corrupted JSONL rows."""
        store.history_file.write_text(
            '{"cursor": 1, "timestamp": "2026-04-01 10:00"}\n'
            '{"cursor": 2, "timestamp": "2026-04-01 10:01", "content": "usable memory"}\n',
            encoding="utf-8",
        )

        result = store.build_dream_prompt()

        assert result is not None
        prompt, cursor = result
        assert cursor == 2
        assert "usable memory" in prompt

    def test_dream_prompt_excludes_memory_file_routing(self, store):
        """新 prompt 不包含 'edit memory.md' 类指令。"""
        prompt = store._dream_template()
        # 不应包含 "edit memory/MEMORY.md" 或类似指令
        assert "edit memory/MEMORY.md" not in prompt
        assert "write memory/MEMORY.md" not in prompt.lower()
        # P1：路由目标从「文件」换成「记忆类型」
        assert 'add_memory(type="preference")' in prompt
        # 明确禁止写记忆文件
        assert "must not write MEMORY.md" in prompt


class TestDreamRunCompletion:
    """The runner's terminal state gates Dream cursor advancement."""

    class _Resp:
        def __init__(self, stop_reason: str = "completed") -> None:
            self.metadata = {"_stop_reason": stop_reason}

    def test_completed_stop_reason_completes(self):
        assert MemoryStore.dream_run_completed(self._Resp())

    @pytest.mark.parametrize(
        "stop_reason",
        ["error", "tool_error", "max_iterations", "cancelled"],
    )
    def test_non_completed_stop_reason_blocks(self, stop_reason: str):
        assert not MemoryStore.dream_run_completed(self._Resp(stop_reason))

    def test_missing_response_metadata_blocks(self):
        assert not MemoryStore.dream_run_completed(None)

    def test_incompletion_reason_names_the_cause(self):
        assert MemoryStore.dream_incompletion_reason(
            self._Resp("max_iterations")
        ) == "stop_reason: max_iterations"
        assert MemoryStore.dream_incompletion_reason(None) == (
            "stop_reason: missing response metadata"
        )


class TestDreamTools:
    def test_dream_tools_are_file_read_plus_memory_write(self, store):
        """Dream 的文件工具只剩读 + skills/ 写，写记忆走记忆工具。"""
        tools = store.build_dream_tools()

        assert set(tools.tool_names) == {
            "read_file",
            "edit_file",
            "apply_patch",
            "write_file",
            "add_memory",
            "memory_delete",
            "memory_stats",
            "consolidate_memory",
        }

    def test_dream_tools_excludes_derived_files(self, store):
        """Dream 对三个记忆文件一个都写不了；可写目录只剩 skills/。"""
        tools = store.build_dream_tools()
        write_tool = next(t for t in tools._tools.values() if "write" in t.name.lower())
        # 派生产物：MEMORY.md 由导出写、USER.md 自 P0 起同样是投影，Dream 无权直写。
        assert store.memory_file not in write_tool._extra_write_allowed_files
        assert store.user_file not in write_tool._extra_write_allowed_files
        # SOUL.md 的写权限也已移除（P1）：价值观不该由定时任务自己改。
        assert store.soul_file not in write_tool._extra_write_allowed_files
        assert not write_tool._extra_write_allowed_files

    @pytest.mark.asyncio
    async def test_dream_cannot_edit_any_memory_file(self, store):
        """MEMORY.md / SOUL.md / USER.md 三者的写入全部被拒绝。"""
        tools = store.build_dream_tools()

        memory_result = await tools.execute(
            "apply_patch",
            {
                "edits": [
                    {
                        "path": "memory/MEMORY.md",
                        "action": "replace",
                        "old_text": "Project X active",
                        "new_text": "Project Y active",
                    }
                ]
            },
        )
        assert "outside allowed directory" in memory_result
        assert "Project Y active" not in store.memory_file.read_text(encoding="utf-8")

        # SOUL.md 写入同样被拒绝（P1 收权）
        before_soul = store.soul_file.read_text(encoding="utf-8")
        soul_result = await tools.execute(
            "edit_file",
            {
                "path": "SOUL.md",
                "old_text": "Helpful",
                "new_text": "Precise",
            },
        )
        assert "outside allowed directory" in soul_result
        assert store.soul_file.read_text(encoding="utf-8") == before_soul

        # USER.md 写入被拒绝（P0：它是记忆库的投影，Dream 无权直写）
        user_result = await tools.execute(
            "write_file",
            {
                "path": "USER.md",
                "content": "# User Profile\n\n- **Name**: Ada\n",
            },
        )
        assert "outside allowed directory" in user_result
        assert not store.user_file.exists() or "**Name**: Ada" not in store.user_file.read_text(
            encoding="utf-8"
        )

    @pytest.mark.asyncio
    async def test_dream_writes_memory_through_the_tool(self, store):
        """Dream 的记忆产出走 add_memory，落库而不是落文件。"""

        from threadkeep.memory.database import MemoryDatabase
        from threadkeep.memory.repository import list_memories

        db = MemoryDatabase(store.workspace)
        db.init_schema()
        tools = store.build_dream_tools()

        result = await tools.execute(
            "add_memory",
            {"content": "项目用 pnpm 管包", "type": "fact", "predicate": "包管理器"},
        )
        assert "已记住" in result

        with db.connect() as conn:
            rows = list_memories(conn, workspace_id="default")
        # fixture 预置的 MEMORY.md 会被 P0 的迁移逻辑收成一条 core-note，
        # 断言时把它排除掉——这里只关心 Dream 自己写的那条。
        from threadkeep.memory.context import is_core_note_record

        written = [r for r in rows if not is_core_note_record(r.id)]
        assert [r.content for r in written] == ["项目用 pnpm 管包"]
        assert written[0].source == "consolidation"
        # Dream 没有文件写权限，但它写进库的内容会被 lifecycle 投影回 MEMORY.md
        # ——这正是「AI 只决定记什么，系统决定文件长什么样」的闭环。
        assert "pnpm" in store.memory_file.read_text(encoding="utf-8")
        assert "<!-- threadkeep:core-view:begin" in store.memory_file.read_text(encoding="utf-8")

    @pytest.mark.asyncio
    async def test_dream_can_write_workspace_skills(self, store):
        tools = store.build_dream_tools()
        target = store.workspace / "skills" / "demo" / "SKILL.md"

        result = await tools.execute(
            "write_file",
            {
                "path": "skills/demo/SKILL.md",
                "content": "---\nname: demo\ndescription: Demo skill.\n---\n\nUse when needed.\n",
            },
        )

        assert "Successfully wrote" in result
        assert target.read_text(encoding="utf-8").startswith("---\nname: demo")

    @pytest.mark.asyncio
    async def test_dream_tools_keep_internal_write_scope_under_full_access(self, store):
        tools = store.build_dream_tools()
        scope = default_workspace_scope(store.workspace, restrict_to_workspace=False)
        outside = store.workspace.parent / f"{store.workspace.name}-outside"
        outside.mkdir()
        outside_target = outside / "escape.txt"
        skill_target = store.workspace / "skills" / "scoped" / "SKILL.md"

        token = bind_workspace_scope(scope)
        try:
            outside_result = await tools.execute(
                "write_file",
                {"path": str(outside_target), "content": "owned"},
            )
            skill_result = await tools.execute(
                "apply_patch",
                {
                    "edits": [
                        {
                            "path": "skills/scoped/SKILL.md",
                            "action": "add",
                            "new_text": "---\nname: scoped\n---\n",
                        }
                    ]
                },
            )
        finally:
            reset_workspace_scope(token)

        assert "outside allowed directory" in outside_result
        assert not outside_target.exists()
        assert "Patch applied" in skill_result
        assert skill_target.read_text(encoding="utf-8").startswith("---\nname: scoped")

    @pytest.mark.asyncio
    async def test_dream_cannot_modify_memory_internal_files(self, store):
        tools = store.build_dream_tools()
        store.history_file.write_text("before\n", encoding="utf-8")
        store._dream_cursor_file.write_text("1", encoding="utf-8")

        history_result = await tools.execute(
            "apply_patch",
            {
                "edits": [
                    {
                        "path": "memory/history.jsonl",
                        "action": "replace",
                        "old_text": "before",
                        "new_text": "after",
                    }
                ]
            },
        )
        cursor_result = await tools.execute(
            "edit_file",
            {
                "path": "memory/.dream_cursor",
                "old_text": "1",
                "new_text": "2",
            },
        )
        history_write_result = await tools.execute(
            "write_file",
            {
                "path": "memory/history.jsonl",
                "content": "after\n",
            },
        )

        assert "outside allowed directory" in history_result
        assert "outside allowed directory" in cursor_result
        assert "outside allowed directory" in history_write_result
        assert store.history_file.read_text(encoding="utf-8") == "before\n"
        assert store._dream_cursor_file.read_text(encoding="utf-8") == "1"

    @pytest.mark.asyncio
    async def test_dream_cannot_create_children_under_canonical_files(self, store):
        tools = store.build_dream_tools()

        memory_child = store.memory_file / "evil.txt"
        user_child = store.user_file / "evil.txt"
        memory_result = await tools.execute(
            "apply_patch",
            {
                "edits": [
                    {
                        "path": "memory/MEMORY.md/evil.txt",
                        "action": "add",
                        "new_text": "owned",
                    }
                ]
            },
        )
        user_result = await tools.execute(
            "write_file",
            {
                "path": "USER.md/evil.txt",
                "content": "owned",
            },
        )

        assert "outside allowed directory" in memory_result
        assert "outside allowed directory" in user_result
        assert not memory_child.exists()
        assert not user_child.exists()


class TestEphemeralDirect:
    """Tests for the ephemeral flag that skips history.jsonl writes for Dream."""

    @pytest.fixture
    def _make_loop(self, tmp_path):
        """Factory fixture that builds a minimal AgentLoop with mocked deps."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from threadkeep.agent.loop import AgentLoop
        from threadkeep.agent.memory import MemoryStore
        from threadkeep.bus.queue import MessageBus

        store = MemoryStore(tmp_path)
        store.write_soul("# Soul")
        store.write_memory("# Memory")

        bus = MessageBus()
        provider = MagicMock()
        provider.get_default_model.return_value = "test-model"
        provider.supports_tools = True
        provider.generation = MagicMock(max_tokens=4096)
        provider.chat_with_retry = AsyncMock(
            return_value=LLMResponse(content="done", tool_calls=[], finish_reason="stop", usage=None)
        )

        with (
            patch("threadkeep.agent.loop.SessionManager"),
            patch("threadkeep.agent.loop.SubagentManager") as mock_sub,
            patch("threadkeep.agent.loop.Consolidator"),
        ):
            mock_sub.return_value.cancel_by_session = AsyncMock(return_value=0)
            loop = AgentLoop(
                bus=bus,
                provider=provider,
                workspace=tmp_path,
                context_window_tokens=32_000,
            )

        return loop, store

    def test_dream_runtime_uses_preset_without_changing_default(self, _make_loop):
        loop, _ = _make_loop
        loop.runtime_resolver._model_presets = {
            "dream": ModelPresetConfig(model="dream-model"),
        }
        loop.dream_model_preset = "dream"

        runtime = loop.dream_runtime()

        assert runtime is not None
        assert runtime.model == "dream-model"
        assert runtime.model_preset == "dream"
        assert loop.model == "test-model"
        assert loop.model_preset is None

    async def test_ephemeral_skips_raw_archive(self, tmp_path, _make_loop):
        """When ephemeral=True, raw_archive must not be called."""
        from unittest.mock import patch

        loop, store = _make_loop

        with patch.object(loop.context.memory, "raw_archive") as mock_archive:
            await loop.process_direct(
                "test", session_key="dream:test", ephemeral=True,
            )
            mock_archive.assert_not_called()

    async def test_non_ephemeral_runs_normally(self, tmp_path, _make_loop):
        """Without ephemeral, the normal path returns the model response."""
        loop, store = _make_loop
        response = await loop.process_direct("test", session_key="cli:normal")

        assert response is not None
        assert response.content == "done"
        loop.provider.chat_with_retry.assert_awaited()

    async def test_ephemeral_sets_ctx_flag(self, tmp_path, _make_loop):
        """Verify that ephemeral=True is forwarded to TurnContext."""
        from unittest.mock import patch

        loop, store = _make_loop

        captured = {}

        original_save = loop._persist_turn

        async def patched_save(ctx):
            captured["ephemeral"] = ctx.ephemeral
            return await original_save(ctx)

        with patch.object(loop, "_persist_turn", side_effect=patched_save):
            await loop.process_direct(
                "test", session_key="dream:check", ephemeral=True,
            )

        assert captured.get("ephemeral") is True

    async def test_default_ephemeral_is_false(self, tmp_path, _make_loop):
        """By default ephemeral is False in TurnContext."""
        from unittest.mock import patch

        loop, store = _make_loop

        captured = {}

        original_save = loop._persist_turn

        async def patched_save(ctx):
            captured["ephemeral"] = ctx.ephemeral
            return await original_save(ctx)

        with patch.object(loop, "_persist_turn", side_effect=patched_save):
            await loop.process_direct("test", session_key="cli:normal")

        assert captured.get("ephemeral") is False

    async def test_ephemeral_response_reports_stop_reason(self, tmp_path, _make_loop):
        loop, store = _make_loop
        loop.provider.chat_with_retry.return_value = LLMResponse(
            content="provider error",
            finish_reason="error",
        )

        resp = await loop.process_direct(
            "test", session_key="dream:error", ephemeral=True,
        )

        assert resp is not None
        assert resp.metadata["_stop_reason"] == "error"
        assert MemoryStore.dream_run_completed(resp) is False

    async def test_completed_response_after_tool_error_is_success(self, _make_loop):
        """A soft tool error is model input, not a second run-level failure state."""
        from unittest.mock import AsyncMock

        from threadkeep.providers.base import ToolCallRequest

        loop, store = _make_loop
        loop.provider.chat_with_retry = AsyncMock(side_effect=[
            LLMResponse(
                content="trying an edit",
                finish_reason="tool_calls",
                tool_calls=[ToolCallRequest(
                    id="call_edit",
                    name="edit_file",
                    arguments={
                        "path": "SOUL.md",
                        "old_text": "text that is not present",
                        "new_text": "replacement",
                    },
                )],
                usage=None,
            ),
            LLMResponse(content="done", finish_reason="stop", tool_calls=[], usage=None),
        ])

        resp = await loop.process_direct(
            "test",
            session_key="dream:handled-tool-error",
            ephemeral=True,
            tools=store.build_dream_tools(),
        )

        assert resp is not None
        assert resp.metadata["_stop_reason"] == "completed"
        assert MemoryStore.dream_run_completed(resp) is True
        second_request = loop.provider.chat_with_retry.await_args_list[1].kwargs["messages"]
        tool_result = next(message for message in second_request if message["role"] == "tool")
        assert "Error" in tool_result["content"]

    async def test_dream_turn_can_skip_unbatched_recent_history(self, tmp_path):
        """Dream must only see the batch selected by build_dream_prompt."""
        from unittest.mock import MagicMock

        from threadkeep.agent.loop import AgentLoop
        from threadkeep.bus.queue import MessageBus

        store = MemoryStore(tmp_path)
        for i in range(60):
            store.append_history(f"entry-{i + 1:02d}")

        result = store.build_dream_prompt(max_entries=20)
        assert result is not None
        prompt, cursor = result
        assert cursor == 20

        captured: dict[str, list[dict]] = {}
        provider = MagicMock()
        provider.get_default_model.return_value = "test-model"
        provider.supports_tools = True
        provider.generation = MagicMock(max_tokens=4096)

        async def chat_with_retry(**kwargs):
            captured["messages"] = kwargs["messages"]
            return LLMResponse(content="done", finish_reason="stop")

        provider.chat_with_retry = chat_with_retry
        loop = AgentLoop(
            bus=MessageBus(),
            provider=provider,
            workspace=tmp_path,
            context_window_tokens=32_000,
        )

        await loop.process_direct(
            prompt,
            session_key="dream:test",
            ephemeral=True,
            tools=store.build_dream_tools(),
        )

        messages = captured["messages"]
        system_prompt = messages[0]["content"]
        request_text = "\n".join(str(message.get("content", "")) for message in messages)
        assert "# Recent History" not in system_prompt
        assert "entry-01" in request_text
        assert "entry-20" in request_text
        assert "entry-21" not in request_text
        assert "entry-60" not in request_text

    async def test_dream_turn_injects_memory_files_once_and_persists_session(self, tmp_path):
        """Dream 看到的是 SQLite 核心视图 + 身份文件；MEMORY.md 只是导出。"""
        from unittest.mock import MagicMock

        from threadkeep.agent.loop import AgentLoop
        from threadkeep.bus.queue import MessageBus
        from threadkeep.memory.database import MemoryDatabase
        from threadkeep.memory.models import Memory, MemoryType
        from threadkeep.memory.repository import add_memory

        markers = {
            "SOUL.md": "DREAM_SOUL_MARKER",
            "USER.md": "DREAM_USER_MARKER",
        }
        store = MemoryStore(tmp_path)
        store.write_soul(markers["SOUL.md"])
        store.write_user(markers["USER.md"])
        store.write_memory("DREAM_MEMORY_FILE_MARKER")
        store.append_history("history-marker")
        (tmp_path / "AGENTS.md").write_text("DREAM_AGENTS_MARKER", encoding="utf-8")

        # 核心事实来自 SQLite（每轮现读），不是 MEMORY.md 文件
        db = MemoryDatabase(tmp_path)
        db.init_schema()
        with db.connect() as conn:
            add_memory(conn, Memory(
                id="dream-core-fact",
                content="DREAM_CORE_FACT_MARKER",
                type=MemoryType.FACT,
                importance_score=0.9,
                scope="user",
                workspace_id="default",
                created_at="2026-11-02T10:00:00Z",
                updated_at="2026-11-02T10:00:00Z",
            ))

        result = store.build_dream_prompt()
        assert result is not None
        prompt, _ = result

        captured: dict[str, list[dict]] = {}
        provider = MagicMock()
        provider.get_default_model.return_value = "test-model"
        provider.supports_tools = True
        provider.generation = MagicMock(max_tokens=4096)

        async def chat_with_retry(**kwargs):
            captured["messages"] = kwargs["messages"]
            return LLMResponse(content="done", finish_reason="stop")

        provider.chat_with_retry = chat_with_retry
        loop = AgentLoop(
            bus=MessageBus(),
            provider=provider,
            workspace=tmp_path,
            context_window_tokens=32_000,
        )
        session_key = "dream:single-memory-copy"

        await loop.process_direct(
            prompt,
            session_key=session_key,
            ephemeral=True,
            tools=store.build_dream_tools(),
        )

        messages = captured["messages"]
        system_prompt = str(messages[0]["content"])
        request_text = "\n".join(str(message.get("content", "")) for message in messages)
        # SOUL / AGENTS 仍作为身份段落注入一次；USER.md 已改由运行时记忆提供，
        # 不再出现在身份段落里（所以这里只断言 SOUL 与核心事实）。
        assert markers["SOUL.md"] in system_prompt
        assert request_text.count(markers["SOUL.md"]) == 1
        assert markers["USER.md"] not in system_prompt
        for marker in ["DREAM_AGENTS_MARKER", "DREAM_CORE_FACT_MARKER"]:
            assert marker in system_prompt
            assert request_text.count(marker) == 1
        assert "DREAM_MEMORY_FILE_MARKER" not in system_prompt
        assert loop.sessions._get_session_path(session_key).exists()


class TestEphemeralHooks:
    """When ephemeral=True, extra hooks must not fire."""

    @pytest.fixture
    def _make_loop_with_spy(self, tmp_path):
        """Build an AgentLoop with a spy hook to verify hook firing behavior."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from threadkeep.agent.hook import AgentHook
        from threadkeep.agent.loop import AgentLoop
        from threadkeep.bus.queue import MessageBus
        from threadkeep.providers.base import LLMResponse

        bus = MessageBus()
        provider = MagicMock()
        provider.get_default_model.return_value = "test-model"
        provider.supports_tools = True
        provider.generation = MagicMock(max_tokens=4096)
        provider.chat_with_retry = AsyncMock(
            return_value=LLMResponse(
                content="done", finish_reason="stop", tool_calls=[], usage=None,
            )
        )

        spy = MagicMock(spec=AgentHook)
        spy.wants_streaming.return_value = False
        spy.before_iteration = AsyncMock()
        spy.after_iteration = AsyncMock()

        with (
            patch("threadkeep.agent.loop.SessionManager"),
            patch("threadkeep.agent.loop.SubagentManager") as mock_sub,
            patch("threadkeep.agent.loop.Consolidator"),
        ):
            mock_sub.return_value.cancel_by_session = AsyncMock(return_value=0)
            loop = AgentLoop(
                bus=bus,
                provider=provider,
                workspace=tmp_path,
                context_window_tokens=32_000,
                hooks=[spy],
            )

        return loop, spy

    async def test_extra_hooks_skipped_when_ephemeral(self, tmp_path, _make_loop_with_spy):
        """When ephemeral=True, extra hooks must not fire."""
        loop, spy = _make_loop_with_spy

        await loop.process_direct(
            "test", session_key="dream:hook-test", ephemeral=True,
        )
        spy.before_iteration.assert_not_called()
        spy.after_iteration.assert_not_called()

    async def test_extra_hooks_fire_for_normal_sessions(self, tmp_path, _make_loop_with_spy):
        """Without ephemeral, extra hooks should fire normally."""
        loop, spy = _make_loop_with_spy

        await loop.process_direct("test", session_key="cli:normal")
        spy.before_iteration.assert_called()

class TestDreamCommitMessage:
    def test_commit_message_reflects_real_diff_not_narrative(self, tmp_path):
        """The Dream commit message must mirror the real git diff and ignore the
        LLM's narrative, so ``/dream-log`` can never lie.

        Regression for the hallucinated-commit bug: commit ``a72ca2a`` claimed a
        "Medical Research" section that never reached the diff.
        """
        import subprocess

        store = MemoryStore(tmp_path)
        store.write_soul("# Soul")
        store.write_memory("# Memory")
        store.git.init()
        store.git.auto_commit("initial state")

        # A real edit to a tracked content file.
        store.write_memory("# Memory\n- DMSO research notes")

        # A lying narrative the old code would have appended verbatim.
        lying = "Added a Medical Research section (Mastic Gum, DMSO) to MEMORY.md"
        diff_body = store.dream_content_diff()
        assert diff_body, "real edit must be detected"
        assert "DMSO research notes" in diff_body
        assert lying not in diff_body

        msg = MemoryStore.build_dream_commit_message(
            "dream: periodic memory consolidation", diff_body,
        )
        assert lying not in msg
        assert "DMSO research notes" in msg

        sha = store.git.auto_commit(msg)
        assert sha is not None
        log = subprocess.check_output(
            ["git", "log", "-1", "--format=%B"],
            cwd=str(tmp_path), text=True,
        ).strip()
        assert "dream: periodic memory consolidation" in log
        assert "DMSO research notes" in log
        assert lying not in log

    def test_commit_message_is_bare_prefix_when_no_changes(self, tmp_path):
        """A no-op Dream run yields only the prefix — never a narrated summary."""
        store = MemoryStore(tmp_path)
        store.write_soul("# Soul")
        store.write_memory("# Memory")
        store.git.init()
        store.git.auto_commit("initial state")

        # No edits at all.
        assert store.dream_content_diff() == ""
        msg = MemoryStore.build_dream_commit_message(
            "dream: manual run", store.dream_content_diff(),
        )
        assert msg == "dream: manual run"

    def test_build_commit_message_ignores_none_and_empty_body(self):
        assert MemoryStore.build_dream_commit_message("dream: x", "") == "dream: x"
        assert MemoryStore.build_dream_commit_message("dream: x", None) == "dream: x"
        assert MemoryStore.build_dream_commit_message("dream: x", "  ") == "dream: x"
        assert (
            MemoryStore.build_dream_commit_message("dream: x", "SOUL.md: +1 -0")
            == "dream: x\n\nSOUL.md: +1 -0"
        )


class TestDreamContentDiff:
    """The ground-truth signal that gates cursor advance and commit messages."""

    def test_empty_when_git_not_initialized(self, store):
        assert store.dream_content_diff() == ""

    def test_empty_when_no_tracked_changes(self, store):
        store.git.init()
        store.git.auto_commit("initial")
        assert store.dream_content_diff() == ""

    def test_ignores_platform_line_ending_normalization(self, store, monkeypatch):
        import subprocess

        system_config = store.workspace / "system.gitconfig"
        global_config = store.workspace / "global.gitconfig"
        system_config.touch()
        global_config.touch()
        subprocess.run(
            [
                "git", "config", "--file", str(system_config),
                "core.autocrlf", "false",
            ],
            check=True,
            capture_output=True,
        )
        monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(system_config))
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))

        store.soul_file.write_bytes(b"# Soul\r\n- Helpful")
        store.memory_file.write_bytes(b"# Memory\r\n- Project X active")
        store.git.init()

        status = subprocess.check_output(
            ["git", "status", "--porcelain", "--", "SOUL.md", "memory/MEMORY.md"],
            cwd=store.workspace,
            text=True,
        )
        assert status == ""
        assert store.dream_content_diff() == ""

    @pytest.mark.parametrize(
        ("before", "after", "changed"),
        [
            (b"# Memory\r\n", b"# Memory\n", False),
            (b"# Memory\n", b"# Memory", True),
            (b"# Memory\r", b"# Memory\n", True),
        ],
    )
    def test_only_ignores_crlf_lf_changes(self, store, before, after, changed):
        store.memory_file.write_bytes(before)
        store.git.init()

        store.memory_file.write_bytes(after)

        assert bool(store.dream_content_diff()) is changed

    def test_reflects_real_content_edits(self, store):
        store.git.init()
        store.git.auto_commit("initial")
        store.write_memory("# Memory\n- DMSO research notes")
        diff = store.dream_content_diff()
        assert diff
        assert "memory/MEMORY.md" in diff
        assert "DMSO research notes" in diff

    def test_ignores_cursor_only_changes(self, store):
        """Advancing the cursor must not count as a productive content edit."""
        store.git.init()
        store.git.auto_commit("initial")
        store.set_last_dream_cursor(99)  # only memory/.dream_cursor changes
        assert store.dream_content_diff() == ""


class TestDreamTemplateP3:
    """P3：dream.md 的路由、定级、预算与汇报要求。"""

    @pytest.fixture
    def template(self) -> str:
        from threadkeep.utils.helpers import load_bundled_template

        content = load_bundled_template("agent/dream.md")
        assert content
        return content

    def test_has_no_file_write_instructions_for_identity_files(self, template):
        targets = ("SOUL.md", "USER.md", "MEMORY.md", "draft")
        offending = [
            line
            for line in template.splitlines()
            if ("write_file" in line or "edit_file" in line)
            and any(target in line for target in targets)
        ]
        assert offending == []

    def test_has_no_draft_generation_section(self, template):
        assert "MEMORY.md.draft" not in template

    def test_routes_to_memory_types(self, template):
        for memory_type in ("preference", "rule", "fact", "experience"):
            assert f"add_memory(type=\"{memory_type}\")" in template

    def test_contains_importance_grading(self, template):
        assert "Importance grading" in template
        assert "0.9+" in template

    def test_contains_budget_awareness(self, template):
        assert "Budget awareness" in template
        assert "character cap" in template

    def test_requires_per_run_reporting_with_reasons(self, template):
        assert "Reporting requirement" in template
        assert "added N, merged M, deleted K, skipped J" in template
        assert "one-sentence reason" in template

    def test_forbids_claiming_any_file_write(self, template):
        assert "禁止声称" in template
        assert "任何其他文件" in template
