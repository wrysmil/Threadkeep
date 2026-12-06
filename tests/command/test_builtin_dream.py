from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from threadkeep.agent.memory import MemoryStore
from threadkeep.bus.events import InboundMessage, OutboundMessage
from threadkeep.command.builtin import (
    build_help_text,
    builtin_command_palette,
    cmd_dream,
    cmd_dream_log,
    cmd_dream_prompt,
    cmd_dream_restore,
)
from threadkeep.command.router import CommandContext
from threadkeep.session.manager import SessionManager
from threadkeep.utils.gitstore import CommitInfo


class _FakeAudit:
    """begin_dream_run 的桩：汇总文案与真实实现一致。"""

    def summary(self) -> str:
        return "没有记忆变化"


class _FakeStore:
    def __init__(
        self,
        git,
        last_dream_cursor: int = 1,
        dream_prompt_result=None,
        content_diff: str = "",
    ):
        self.git = git
        self._last_dream_cursor = last_dream_cursor
        self._dream_prompt_result = dream_prompt_result
        self._content_diff = content_diff
        self.compact_history_called = False
        self.dream_runs: list[tuple[str, str]] = []
        self.recent_dream_runs_result: list[dict] = []

    def begin_dream_run(self, *, trigger: str, model: str = ""):
        return _FakeAudit()

    def end_dream_run(self, *, status: str, error: str = ""):
        self.dream_runs.append((status, error))
        return None

    def recent_dream_runs(self, *, limit: int = 10):
        return self.recent_dream_runs_result

    def get_last_dream_cursor(self) -> int:
        return self._last_dream_cursor

    def build_dream_prompt(self):
        return self._dream_prompt_result

    def build_dream_tools(self):
        return None

    def set_last_dream_cursor(self, value: int) -> None:
        self._last_dream_cursor = value

    def dream_content_diff(self) -> str:
        return self._content_diff

    def compact_history(self) -> None:
        self.compact_history_called = True


class _FakeGit:
    def __init__(
        self,
        *,
        initialized: bool = True,
        commits: list[CommitInfo] | None = None,
        diff_map: dict[str, tuple[CommitInfo, str] | None] | None = None,
        revert_result: str | None = None,
    ):
        self._initialized = initialized
        self._commits = commits or []
        self._diff_map = diff_map or {}
        self._revert_result = revert_result
        self.revert_calls: list[tuple[str, str | None]] = []

    def is_initialized(self) -> bool:
        return self._initialized

    def log(
        self,
        max_entries: int = 20,
        message_prefix: str | None = None,
    ) -> list[CommitInfo]:
        commits = self._commits
        if message_prefix is not None:
            commits = [c for c in commits if c.message.startswith(message_prefix)]
        return commits[:max_entries]

    def show_commit_diff(
        self,
        sha: str,
        max_entries: int = 20,
        message_prefix: str | None = None,
    ):
        result = self._diff_map.get(sha)
        if result and message_prefix is not None and not result[0].message.startswith(message_prefix):
            return None
        return result

    def revert(self, sha: str, *, message_prefix: str | None = None) -> str | None:
        self.revert_calls.append((sha, message_prefix))
        return self._revert_result

    def auto_commit(self, message: str) -> str | None:
        return None


class _FakeBus:
    def __init__(self):
        self.outbound = []

    async def publish_outbound(self, message):
        self.outbound.append(message)


def _make_sessions(tmp_path) -> SessionManager:
    return SessionManager(
        tmp_path / "workspace",
        sessions_root=tmp_path / "runtime",
    )


def _make_ctx(raw: str, git: _FakeGit, *, args: str = "", last_dream_cursor: int = 1) -> CommandContext:
    msg = InboundMessage(channel="cli", sender_id="u1", chat_id="direct", content=raw)
    store = _FakeStore(git, last_dream_cursor=last_dream_cursor)
    loop = SimpleNamespace(consolidator=SimpleNamespace(store=store))
    return CommandContext(msg=msg, session=None, key=msg.session_key, raw=raw, args=args, loop=loop)


def _make_dream_ctx(tmp_path) -> tuple[CommandContext, _FakeBus]:
    msg = InboundMessage(channel="cli", sender_id="u1", chat_id="direct", content="/dream")
    store = _FakeStore(_FakeGit(initialized=False), dream_prompt_result=None)
    bus = _FakeBus()
    loop = SimpleNamespace(
        bus=bus,
        context=SimpleNamespace(memory=store, timezone="UTC"),
        sessions=_make_sessions(tmp_path),
    )
    ctx = CommandContext(msg=msg, session=None, key=msg.session_key, raw="/dream", args="", loop=loop)
    return ctx, bus


def _make_dream_prompt_ctx(tmp_path, raw: str = "/dream-prompt", args: str = "") -> CommandContext:
    msg = InboundMessage(channel="cli", sender_id="u1", chat_id="direct", content=raw)
    loop = SimpleNamespace(context=SimpleNamespace(memory=MemoryStore(tmp_path)))
    return CommandContext(msg=msg, session=None, key=msg.session_key, raw=raw, args=args, loop=loop)


@pytest.mark.asyncio
async def test_dream_no_history_explains_how_to_create_input(tmp_path) -> None:
    ctx, bus = _make_dream_ctx(tmp_path)

    immediate = await cmd_dream(ctx)
    await asyncio.sleep(0)

    assert immediate.content == "Dreaming..."
    assert len(bus.outbound) == 1
    content = bus.outbound[0].content
    assert "Dream has no conversation history to process yet." in content
    assert "`memory/history.jsonl`" in content
    assert "idle auto-compact" in content
    assert "Dream cursor" in content
    assert "agents.defaults.idleCompactAfterMinutes" in content
    assert "/dream-prompt" in content


@pytest.mark.asyncio
async def test_dream_internal_run_silences_progress(tmp_path) -> None:
    msg = InboundMessage(channel="feishu", sender_id="u1", chat_id="chat1", content="/dream")
    store = _FakeStore(_FakeGit(initialized=False), dream_prompt_result=("dream prompt", 123))
    bus = _FakeBus()
    calls = []

    async def process_direct(*args, **kwargs):
        calls.append((args, kwargs))
        return OutboundMessage(
            channel="cli",
            chat_id="direct",
            content="done",
            metadata={"_stop_reason": "completed"},
        )

    dream_runtime = object()
    loop = SimpleNamespace(
        bus=bus,
        context=SimpleNamespace(memory=store, timezone="UTC"),
        sessions=_make_sessions(tmp_path),
        process_direct=process_direct,
        dream_runtime=lambda: dream_runtime,
    )
    ctx = CommandContext(msg=msg, session=None, key=msg.session_key, raw="/dream", args="", loop=loop)

    await cmd_dream(ctx)
    await asyncio.sleep(0)

    assert len(calls) == 1
    assert callable(calls[0][1]["on_progress"])
    assert calls[0][1]["runtime"] is dream_runtime


def _build_runnable_dream(
    tmp_path,
    *,
    initialized: bool,
    content_diff: str,
    stop_reason: str = "completed",
    tool_error: bool = False,
) -> tuple[CommandContext, _FakeStore]:
    """Build a /dream ctx whose run is driven by a canned stop reason + diff."""
    msg = InboundMessage(channel="cli", sender_id="u1", chat_id="direct", content="/dream")
    store = _FakeStore(
        _FakeGit(initialized=initialized),
        last_dream_cursor=5,
        dream_prompt_result=("dream prompt", 42),
        content_diff=content_diff,
    )

    async def process_direct(*args, **kwargs):
        if tool_error:
            await kwargs["on_progress"](
                "",
                tool_events=[{
                    "phase": "error",
                    "name": "edit_file",
                    "error": "edit failed",
                }],
            )
        return OutboundMessage(
            channel="cli",
            chat_id="direct",
            content="done",
            metadata={"_stop_reason": stop_reason},
        )

    bus = _FakeBus()
    loop = SimpleNamespace(
        bus=bus,
        context=SimpleNamespace(memory=store, timezone="UTC"),
        sessions=_make_sessions(tmp_path),
        process_direct=process_direct,
        dream_runtime=lambda: None,
    )
    ctx = CommandContext(msg=msg, session=None, key=msg.session_key, raw="/dream", args="", loop=loop)
    return ctx, store


@pytest.mark.asyncio
async def test_dream_advances_cursor_when_diff_nonempty(tmp_path) -> None:
    """A completed run with a real file delta advances the cursor."""
    ctx, store = _build_runnable_dream(tmp_path, initialized=True, content_diff="SOUL.md: +1 -0")
    await cmd_dream(ctx)
    await asyncio.sleep(0)
    assert store._last_dream_cursor == 42


@pytest.mark.asyncio
async def test_dream_advances_cursor_on_completed_noop(tmp_path) -> None:
    """A completed no-op has processed the batch and must not repeat it."""
    ctx, store = _build_runnable_dream(tmp_path, initialized=True, content_diff="")
    await cmd_dream(ctx)
    await asyncio.sleep(0)
    assert store._last_dream_cursor == 42
    assert "没有记忆变化" in ctx.loop.bus.outbound[0].content


@pytest.mark.asyncio
async def test_dream_keeps_cursor_when_incomplete_with_diff(tmp_path) -> None:
    """An incomplete run remains retryable even if it left a partial edit."""
    ctx, store = _build_runnable_dream(
        tmp_path,
        initialized=True,
        content_diff="SOUL.md: +1 -0",
        stop_reason="length",
    )
    await cmd_dream(ctx)
    await asyncio.sleep(0)
    assert store._last_dream_cursor == 5
    assert "did not complete" in ctx.loop.bus.outbound[0].content


@pytest.mark.asyncio
async def test_dream_advances_cursor_when_completed_after_tool_error(tmp_path) -> None:
    """A handled tool failure does not invalidate a normally completed run."""
    ctx, store = _build_runnable_dream(
        tmp_path,
        initialized=True,
        content_diff="",
        tool_error=True,
    )
    await cmd_dream(ctx)
    await asyncio.sleep(0)
    assert store._last_dream_cursor == 42
    assert "没有记忆变化" in ctx.loop.bus.outbound[0].content


@pytest.mark.asyncio
async def test_dream_noop_batch_unlocks_following_history(tmp_path) -> None:
    """A no-op first batch must not starve later history entries."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = MemoryStore(workspace)
    store.write_soul("# Soul")
    store.write_memory("# Memory")
    for index in range(1, 22):
        store.append_history(f"entry-{index:02d}")
    store.git.init()

    processed_prompts: list[str] = []

    async def process_direct(prompt, *args, **kwargs):
        processed_prompts.append(prompt)
        return OutboundMessage(
            channel="cli",
            chat_id="direct",
            content="done",
            metadata={"_stop_reason": "completed"},
        )

    msg = InboundMessage(channel="cli", sender_id="u1", chat_id="direct", content="/dream")
    bus = _FakeBus()
    loop = SimpleNamespace(
        bus=bus,
        context=SimpleNamespace(memory=store, timezone="UTC"),
        sessions=_make_sessions(tmp_path),
        process_direct=process_direct,
        dream_runtime=lambda: None,
    )
    ctx = CommandContext(msg=msg, session=None, key=msg.session_key, raw="/dream", args="", loop=loop)

    await cmd_dream(ctx)
    await asyncio.sleep(0)

    assert len(processed_prompts) == 1
    assert "entry-20" in processed_prompts[0]
    assert "entry-21" not in processed_prompts[0]
    assert store.get_last_dream_cursor() == 20
    next_result = store.build_dream_prompt()
    assert next_result is not None
    next_prompt, next_cursor = next_result
    assert next_cursor == 21
    assert "entry-21" in next_prompt
    assert "entry-01" not in next_prompt


@pytest.mark.asyncio
async def test_dream_non_git_falls_back_to_completion_gate(tmp_path) -> None:
    """Non-git workspaces use the same normal-completion gate."""
    ctx, store = _build_runnable_dream(
        tmp_path, initialized=False, content_diff="", stop_reason="completed",
    )
    await cmd_dream(ctx)
    await asyncio.sleep(0)
    assert store._last_dream_cursor == 42  # advanced via completion fallback


@pytest.mark.asyncio
async def test_dream_log_lists_recent_runs() -> None:
    """``/dream-log`` 读审计表，展示最近几次整理的计数。"""
    git = _FakeGit(initialized=True)
    ctx = _make_ctx("/dream-log", git, last_dream_cursor=5)
    ctx.loop.consolidator.store.recent_dream_runs_result = [
        {
            "run_id": "r1",
            "workspace_id": "default",
            "trigger": "cron",
            "status": "completed",
            "entries_read": 3,
            "added": 2,
            "updated": 1,
            "deleted": 0,
            "skipped": 1,
            "model": "m1",
            "error": "",
            "started_at": "2026-04-04T12:00:00+00:00",
            "finished_at": "2026-04-04T12:00:30+00:00",
        }
    ]

    out = await cmd_dream_log(ctx)

    assert "## Dream 整理记录" in out.content
    assert "[completed]" in out.content
    assert "来源 cron" in out.content
    assert "新增 2 / 更新 1 / 删除 0 / 跳过 1" in out.content
    # Dream 不再改文件，提示语要指向记忆库
    assert "memories 表" in out.content


@pytest.mark.asyncio
async def test_dream_log_before_first_run_is_clear() -> None:
    git = _FakeGit(initialized=False)

    out = await cmd_dream_log(_make_ctx("/dream-log", git, last_dream_cursor=0))

    assert "Dream has not run yet." in out.content
    assert "Run `/dream`" in out.content
    assert "/dream-prompt" in out.content


@pytest.mark.asyncio
async def test_dream_log_without_runs_says_so() -> None:
    git = _FakeGit(initialized=True)
    ctx = _make_ctx("/dream-log", git, last_dream_cursor=5)
    ctx.loop.consolidator.store.recent_dream_runs_result = []

    out = await cmd_dream_log(ctx)

    assert "还没有留下整理记录" in out.content


@pytest.mark.asyncio
async def test_dream_restore_explains_per_record_deletion() -> None:
    """回滚已改为按条删除：命令必须说清怎么做，而不是留一个假按钮。"""
    git = _FakeGit(initialized=True)

    out = await cmd_dream_restore(_make_ctx("/dream-restore", git))

    assert "按条删除" in out.content
    assert "memory_delete" in out.content
    assert "/dream-log" in out.content
    # 不再展示 git commit 列表
    assert "Choose a Dream memory version to restore." not in out.content


@pytest.mark.asyncio
async def test_dream_restore_with_sha_still_explains() -> None:
    git = _FakeGit(initialized=True, revert_result="eeee9999")

    out = await cmd_dream_restore(
        _make_ctx("/dream-restore abcd1234", git, args="abcd1234")
    )

    assert "按条删除" in out.content
    assert not git.revert_calls  # 不再调用 git revert


@pytest.mark.asyncio
async def test_dream_prompt_reports_default_prompt(tmp_path) -> None:
    out = await cmd_dream_prompt(_make_dream_prompt_ctx(tmp_path))

    assert "Dream memory instructions: Threadkeep default" in out.content
    assert "prompts/dream.md" in out.content
    assert str(tmp_path) not in out.content
    assert "/dream-prompt init" in out.content


@pytest.mark.asyncio
async def test_dream_prompt_init_copies_default_prompt(tmp_path) -> None:
    ctx = _make_dream_prompt_ctx(tmp_path, "/dream-prompt init", "init")

    out = await cmd_dream_prompt(ctx)

    prompt_file = tmp_path / "prompts" / "dream.md"
    assert "Created Dream memory instructions" in out.content
    assert "prompts/dream.md" in out.content
    assert str(tmp_path) not in out.content
    assert "fully replaces Threadkeep's default Dream guide" in out.content
    assert prompt_file.read_text(encoding="utf-8") == MemoryStore.default_dream_prompt() + "\n"


@pytest.mark.asyncio
async def test_dream_prompt_init_does_not_overwrite_existing_prompt(tmp_path) -> None:
    prompt_file = tmp_path / "prompts" / "dream.md"
    prompt_file.parent.mkdir()
    prompt_file.write_text("custom", encoding="utf-8")
    ctx = _make_dream_prompt_ctx(tmp_path, "/dream-prompt init", "init")

    out = await cmd_dream_prompt(ctx)

    assert "already exist" in out.content
    assert "prompts/dream.md" in out.content
    assert str(tmp_path) not in out.content
    assert prompt_file.read_text(encoding="utf-8") == "custom"


@pytest.mark.asyncio
async def test_dream_prompt_init_recreates_empty_prompt(tmp_path) -> None:
    prompt_file = tmp_path / "prompts" / "dream.md"
    prompt_file.parent.mkdir()
    prompt_file.write_text("  \n", encoding="utf-8")
    ctx = _make_dream_prompt_ctx(tmp_path, "/dream-prompt init", "init")

    out = await cmd_dream_prompt(ctx)

    assert "Created Dream memory instructions" in out.content
    assert prompt_file.read_text(encoding="utf-8") == MemoryStore.default_dream_prompt() + "\n"


def test_dream_prompt_command_in_help_and_palette() -> None:
    palette = builtin_command_palette()
    dream_prompt = next(item for item in palette if item["command"] == "/dream-prompt")

    assert dream_prompt["arg_hint"] == "[init]"
    assert dream_prompt["lifecycle"] == "side_channel"
    assert dream_prompt["accepts_args"] is True
    assert "/dream-prompt [init]" in build_help_text()

