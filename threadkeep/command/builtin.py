"""Built-in slash command handlers."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, cast

from loguru import logger

from threadkeep import __version__
from threadkeep.bus.events import INBOUND_META_USER_SHELL, OutboundMessage
from threadkeep.command.router import CommandContext, CommandRouter, normalize_command_text
from threadkeep.providers.base import LLMUsage
from threadkeep.utils.helpers import build_status_content
from threadkeep.utils.restart import set_restart_notice_to_env
from threadkeep.utils.workspace_prompts import initialize_workspace_prompt

if TYPE_CHECKING:
    from threadkeep.agent.loop import AgentLoop
    from threadkeep.session.manager import Session

# WebUI protocol contract for how a slash command participates in turn state:
# - side_channel: returns control text without starting or ending an agent turn.
# - finalize_active_turn: side-channel command that also closes the active UI turn.
# - stop_active_turn: cancels the active turn; WebUI may intercept exact submits.
# - agent_turn: always enters the normal agent path.
# - agent_turn_with_args: no args is side-channel usage; args enter the agent path.
CommandLifecycle = Literal[
    "side_channel",
    "finalize_active_turn",
    "stop_active_turn",
    "agent_turn",
    "agent_turn_with_args",
]

USER_SHELL_COMMAND = "/__shell"


@dataclass(frozen=True)
class BuiltinCommandSpec:
    command: str
    title: str
    description: str
    icon: str
    arg_hint: str = ""
    lifecycle: CommandLifecycle = "side_channel"
    accepts_args: bool = False

    def as_dict(self) -> dict[str, str | bool]:
        return {
            "command": self.command,
            "title": self.title,
            "description": self.description,
            "icon": self.icon,
            "arg_hint": self.arg_hint,
            "lifecycle": self.lifecycle,
            "accepts_args": self.accepts_args,
        }


BUILTIN_COMMAND_SPECS: tuple[BuiltinCommandSpec, ...] = (
    BuiltinCommandSpec(
        "/new",
        "New chat",
        "Reset this chat and start a fresh conversation.",
        "square-pen",
        lifecycle="finalize_active_turn",
    ),
    BuiltinCommandSpec(
        "/compact",
        "Compact context",
        "Compact this chat's context and continue the conversation.",
        "archive",
    ),
    BuiltinCommandSpec(
        "/stop",
        "Stop current task",
        "Cancel the active agent turn for this chat.",
        "square",
        lifecycle="stop_active_turn",
    ),
    BuiltinCommandSpec(
        "/restart",
        "Restart Threadkeep",
        "Restart the bot process.",
        "rotate-cw",
    ),
    BuiltinCommandSpec(
        "/status",
        "Show status",
        "Display runtime, provider, and channel status.",
        "activity",
    ),
    BuiltinCommandSpec(
        "/model",
        "Switch model preset",
        "Show or switch the active model preset.",
        "brain",
        "[preset]",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/history",
        "Show conversation history",
        "Print the last N persisted conversation messages.",
        "history",
        "[n]",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/goal",
        "Start long-running goal",
        "Tell the agent to treat the request as a long-running goal.",
        "activity",
        "<goal>",
        lifecycle="agent_turn_with_args",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/plan",
        "Plan before acting",
        "Ask the agent to produce a step-by-step execution plan before doing the work.",
        "list-checks",
        "<task>",
        lifecycle="agent_turn_with_args",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/feedback",
        "Send feedback",
        "发送关于当前会话的反馈",
        "message-square",
        "<text>",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/trigger",
        "Create named local trigger",
        "Create a named CLI trigger bound to this chat session.",
        "zap",
        "<name>",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/dream",
        "Run Dream",
        "Manually trigger memory consolidation.",
        "sparkles",
    ),
    BuiltinCommandSpec(
        "/dream-log",
        "Show Dream log",
        "Show what the last Dream consolidation changed.",
        "book-open",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/dream-restore",
        "Restore memory",
        "Revert memory to a previous Dream snapshot.",
        "undo-2",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/dream-prompt",
        "Dream memory",
        "Tell Dream how to organize this workspace's memory.",
        "file-text",
        "[init]",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/审查记忆",
        "Review memory",
        "本次工作区记忆巡检；带「同意」确认到期条目，「盘账」跑合并/归档，「盘账 预演」先看会发生什么。",
        "clipboard-check",
        "[同意|盘账|盘账 预演]",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/evaluator-prompt",
        "Heartbeat evaluator",
        "Customize the heartbeat notification gate prompt for this workspace.",
        "file-text",
        "[init]",
        accepts_args=True,
    ),
    BuiltinCommandSpec(
        "/skill",
        "List skills",
        "List all enabled skills available to the agent.",
        "wrench",
    ),
    BuiltinCommandSpec(
        "/help",
        "Show help",
        "List available slash commands.",
        "circle-help",
    ),
    BuiltinCommandSpec(
        "/pairing",
        "Manage pairing",
        "List, approve, deny or revoke pairing requests.",
        "shield",
        "[list|approve <code>|deny <code>|revoke <user_id>]",
        accepts_args=True,
    ),
)


def builtin_command_palette() -> list[dict[str, str | bool]]:
    """Return structured command metadata for UI command palettes."""
    return [spec.as_dict() for spec in BUILTIN_COMMAND_SPECS]


def builtin_command_starts_agent_turn(text: str) -> bool:
    """Return whether WebUI ingress should expect a normal agent lifecycle."""
    normalized = normalize_command_text(text)
    command, separator, args = normalized.partition(" ")
    spec = next(
        (item for item in BUILTIN_COMMAND_SPECS if item.command == command.lower()),
        None,
    )
    if spec is None or (separator and not spec.accepts_args):
        return True
    if spec.lifecycle == "agent_turn":
        return True
    return spec.lifecycle == "agent_turn_with_args" and bool(args.strip())


async def cmd_stop(ctx: CommandContext) -> OutboundMessage:
    """Cancel all active tasks and subagents for the session."""
    loop = ctx.loop
    msg = ctx.msg
    total = await loop._cancel_active_tasks(ctx.key)  # pyright: ignore[reportPrivateUsage]
    # Also drain pending queue to prevent mid-turn injection deadlock
    pending = loop._pending_queues.pop(ctx.key, None)  # pyright: ignore[reportPrivateUsage]
    if pending is not None:
        while not pending.empty():
            try:
                pending.get_nowait()
                total += 1
            except Exception:
                break
    content = f"Stopped {total} task(s)." if total else "No active task to stop."
    return OutboundMessage(
        channel=msg.channel, chat_id=msg.chat_id, content=content,
        metadata=dict(msg.metadata or {})
    )


async def cmd_restart(ctx: CommandContext) -> OutboundMessage:
    """Restart the process."""
    msg = ctx.msg
    set_restart_notice_to_env(
        channel=msg.channel,
        chat_id=msg.chat_id,
        metadata=dict(msg.metadata or {}),
    )

    async def _do_restart():
        await asyncio.sleep(1)
        argv = [sys.executable, "-m", "threadkeep"] + sys.argv[1:]
        mode = ctx.loop.restart_mode or "auto"
        if mode == "auto":
            mode = "spawn" if sys.platform == "win32" else "exec"
        if mode == "exec":
            os.execv(sys.executable, argv)
            return
        if mode == "spawn":
            kwargs: dict[str, Any] = {}
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            subprocess.Popen(argv, **kwargs)
        os._exit(0)

    asyncio.create_task(_do_restart())
    return OutboundMessage(
        channel=msg.channel, chat_id=msg.chat_id, content="Restarting...",
        metadata=dict(msg.metadata or {})
    )


async def cmd_status(ctx: CommandContext) -> OutboundMessage:
    """Build an outbound status message for a session."""
    loop = ctx.loop
    session = ctx.session or loop.sessions.get_or_create(ctx.key)
    runtime = ctx.runtime or loop.runtime_for_session(session)
    ctx_est = 0
    with suppress(Exception):
        ctx_est, _ = loop.consolidator.estimate_session_prompt_tokens(
            session,
            runtime=runtime,
        )
    last_usage = LLMUsage.from_dict(session.metadata.get("_last_usage"))
    if ctx_est <= 0:
        ctx_est = last_usage.input_tokens if last_usage is not None else 0

    # Fetch web search provider usage (best-effort, never blocks the response)
    search_usage_text: str | None = None
    # Never let usage fetch break /status
    with suppress(Exception):
        from threadkeep.utils.searchusage import fetch_search_usage
        search_cfg = loop.web_config.search
        usage = await fetch_search_usage(
            provider=search_cfg.provider,
            api_key=search_cfg.api_key or None,
        )
        search_usage_text = usage.format()
    active_tasks = loop._active_tasks.get(ctx.key, [])  # pyright: ignore[reportPrivateUsage]
    task_count = sum(1 for t in active_tasks if not t.done())
    with suppress(Exception):
        task_count += loop.subagents.get_running_count_by_session(ctx.key)
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=build_status_content(
            version=__version__, model=runtime.model,
            start_time=loop._start_time, last_usage=last_usage,  # pyright: ignore[reportPrivateUsage]
            context_window_tokens=runtime.context_window_tokens,
            session_msg_count=len(session.get_history(max_messages=0)),
            context_tokens_estimate=ctx_est,
            search_usage_text=search_usage_text,
            active_task_count=task_count,
            max_completion_tokens=runtime.generation.max_tokens,
        ),
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


async def cmd_new(ctx: CommandContext) -> OutboundMessage:
    """Stop active task and start a fresh session."""
    loop = ctx.loop
    await loop._cancel_active_tasks(ctx.key)  # pyright: ignore[reportPrivateUsage]
    loop.discard_session_file_state(ctx.key)
    session = ctx.session or loop.sessions.get_or_create(ctx.key)
    snapshot = list(session.messages)
    archive_snapshot = None
    runtime = None
    if session.last_archived < len(snapshot):
        runtime = ctx.runtime or loop.runtime_for_session(session)
        archive_snapshot = replace(
            session,
            messages=snapshot,
            metadata=dict(session.metadata),
            provider_state=None,
        )
    session.clear()
    loop.sessions.save(session)
    loop.sessions.invalidate(session.key)
    if archive_snapshot is not None and runtime is not None:
        loop.schedule_background(
            loop.consolidator.archive_session(  # pyright: ignore[reportUnknownMemberType]
                archive_snapshot,
                archive_end=len(snapshot),
                runtime=runtime,
            )
        )
    return OutboundMessage(
        channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
        content="New session started.",
        metadata=dict(ctx.msg.metadata or {})
    )


async def cmd_compact(ctx: CommandContext) -> None:
    """Compact the current session without resetting the conversation."""
    loop = ctx.loop
    session = ctx.session or loop.sessions.get_or_create(ctx.key)
    runtime = ctx.runtime or loop.runtime_for_session(session)
    delivery = loop.turn_delivery_factory.create(ctx.msg, ctx.key)

    try:
        summary = await loop.consolidator.compact_idle_session(
            ctx.key,
            runtime=runtime,
            events=delivery.events,
        )
    except Exception:
        logger.exception("Manual context compaction failed for {}", ctx.key)
        return

    if summary:
        refreshed = loop.sessions.get_or_create(ctx.key)
        refreshed.provider_state = None
        loop.sessions.save(refreshed)


def _format_preset_names(names: list[str]) -> str:
    return ", ".join(f"`{name}`" for name in names) if names else "(none configured)"


def _model_preset_names(loop: AgentLoop) -> list[str]:
    names = set(loop.model_presets)
    names.add("default")
    return ["default", *sorted(name for name in names if name != "default")]


def _command_error_message(exc: Exception) -> str:
    return str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)


def _model_command_status(loop: AgentLoop, session: Session) -> str:
    names = _model_preset_names(loop)
    try:
        runtime = loop.runtime_for_session(session, recover_removed=False)
    except (KeyError, ValueError) as exc:
        return "\n".join([
            "## Model",
            f"- Current selection error: {_command_error_message(exc)}",
            f"- Available presets: {_format_preset_names(names)}",
            "- Switch with `/model <preset>`.",
        ])
    active = runtime.model_preset or "default"
    return "\n".join([
        "## Model",
        f"- Current model: `{runtime.model}`",
        f"- Current preset: `{active}`",
        f"- Available presets: {_format_preset_names(names)}",
    ])


async def cmd_model(ctx: CommandContext) -> OutboundMessage:
    """Show or switch model presets."""
    loop = ctx.loop
    args = ctx.args.strip()
    metadata = {**dict(ctx.msg.metadata or {}), "render_as": "text"}

    if not args:
        session = ctx.session or loop.sessions.get_or_create(ctx.key)
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content=_model_command_status(loop, session),
            metadata=metadata,
        )

    name = args
    try:
        runtime = loop.set_session_model_preset(ctx.key, name)
    except (KeyError, ValueError) as exc:
        names = _model_preset_names(loop)
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content=(
                f"Could not switch model preset: {_command_error_message(exc)}\n\n"
                f"Available presets: {_format_preset_names(names)}"
            ),
            metadata=metadata,
        )

    max_tokens = runtime.generation.max_tokens
    lines = [
        f"Switched model preset to `{runtime.model_preset}`.",
        "- Scope: current session",
        f"- Model: `{runtime.model}`",
        f"- Context window: {runtime.context_window_tokens}",
    ]
    lines.append(f"- Max output tokens: {max_tokens}")
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content="\n".join(lines),
        metadata=metadata,
    )


async def cmd_dream(ctx: CommandContext) -> OutboundMessage:
    """Manually trigger a Dream consolidation run."""
    import time

    loop = ctx.loop
    msg = ctx.msg

    async def _run_dream():
        from threadkeep.agent.memory import MemoryStore

        async def _silent(*_args: Any, **_kwargs: Any) -> None:
            pass

        dream_session_key = MemoryStore.dream_session_key
        build_dream_commit_message = MemoryStore.build_dream_commit_message
        prune_dream_sessions = MemoryStore.prune_dream_sessions

        store = loop.context.memory
        content = ""
        resp = None
        diff_body = ""
        audit = None
        run_status = "completed"
        run_error = ""
        t0 = time.monotonic()
        try:
            result = store.build_dream_prompt()
            if result is None:
                await loop.bus.publish_outbound(OutboundMessage(
                    channel=msg.channel, chat_id=msg.chat_id,
                    content=_format_dream_no_input_message(),
                    metadata={"render_as": "text"},
                ))
                return
            prompt, last_cursor = result
            key = dream_session_key()
            dream_runtime = loop.dream_runtime()
            audit = store.begin_dream_run(
                trigger="manual",
                model=str(getattr(dream_runtime, "model", "") or ""),
            )
            resp = await loop.process_direct(
                prompt,
                session_key=key,
                ephemeral=True,
                tools=store.build_dream_tools(),
                on_progress=_silent,
                runtime=dream_runtime,
            )
            elapsed = time.monotonic() - t0
            # The real file delta grounds the audit record; normal completion
            # decides whether this history batch has finished processing.
            diff_body = store.dream_content_diff()
            completed = MemoryStore.dream_run_completed(resp)
            if completed:
                store.set_last_dream_cursor(last_cursor)
                # 计数来自审计句柄（真实写入决策），不是模型的自述。
                summary = audit.summary() if audit else "整理完成"
                content = (
                    f"Dream 已整理（{elapsed:.1f}s）：{summary}。"
                    "MEMORY.md / USER.md 已从记忆库重新生成。"
                )
            else:
                reason = MemoryStore.dream_incompletion_reason(resp)
                run_status, run_error = "failed", reason
                content = (
                    f"Dream did not complete after {elapsed:.1f}s ({reason}); "
                    "memory cursor was not advanced."
                )
        except Exception as e:
            elapsed = time.monotonic() - t0
            run_status, run_error = "failed", str(e)
            content = f"Dream failed after {elapsed:.1f}s: {e}"
        finally:
            if audit is not None:
                store.end_dream_run(status=run_status, error=run_error)
            if store.git.is_initialized():
                commit_msg = build_dream_commit_message("dream: manual run", diff_body)
                sha = store.git.auto_commit(commit_msg)
                if sha:
                    content += f" (commit {sha})"
            store.compact_history()
            prune_dream_sessions(loop.sessions)
        await loop.bus.publish_outbound(OutboundMessage(
            channel=msg.channel, chat_id=msg.chat_id, content=content,
        ))

    asyncio.create_task(_run_dream())
    return OutboundMessage(
        channel=msg.channel, chat_id=msg.chat_id, content="Dreaming...",
    )


async def cmd_dream_prompt(ctx: CommandContext) -> OutboundMessage:
    """Show or set up the workspace Dream memory instructions."""
    store = ctx.loop.context.memory
    path = store.dream_prompt_file
    display_path = path.relative_to(store.workspace).as_posix()
    args = ctx.args.strip().lower()

    if args == "init":
        if not initialize_workspace_prompt(path, store.default_dream_prompt()):
            content = (
                f"Dream memory instructions already exist at `{display_path}`.\n\n"
                "Edit that file, or delete/empty it to return to Threadkeep's default."
            )
        else:
            content = (
                f"Created Dream memory instructions at `{display_path}`.\n\n"
                "Edit that file to teach Dream how to organize memory. "
                "This fully replaces Threadkeep's default Dream guide for this workspace. "
                "Delete or empty it to return to Threadkeep's default."
            )
    elif args:
        content = "Usage: /dream-prompt [init]"
    elif store.has_dream_prompt_override():
        content = (
            "Dream memory instructions: custom for this workspace\n\n"
            f"- Path: `{display_path}`\n"
            "- Delete or empty this file to return to Threadkeep's default."
        )
    else:
        content = (
            "Dream memory instructions: Threadkeep default\n\n"
            f"- Editable file: `{display_path}`\n"
            "- Run `/dream-prompt init` to create an editable copy."
        )

    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=content,
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


async def cmd_evaluator_prompt(ctx: CommandContext) -> OutboundMessage:
    """Show or set up the workspace heartbeat evaluator prompt."""
    from threadkeep.utils.evaluator import (
        default_evaluator_prompt,
        evaluator_prompt_file,
        has_evaluator_prompt_override,
    )

    workspace = ctx.loop.context.memory.workspace
    path = evaluator_prompt_file(workspace)
    display_path = path.relative_to(workspace).as_posix()
    args = ctx.args.strip().lower()

    if args == "init":
        if not initialize_workspace_prompt(path, default_evaluator_prompt()):
            content = (
                f"Heartbeat evaluator prompt already exists at `{display_path}`.\n\n"
                "Edit that file, or delete/empty it to return to Threadkeep's default."
            )
        else:
            content = (
                f"Created heartbeat evaluator prompt at `{display_path}`.\n\n"
                "Edit that file to control when the heartbeat notification gate speaks. "
                "It must still instruct the model to call the `evaluate_notification` tool, "
                "otherwise the gate fails closed and stays silent. "
                "Delete or empty it to return to threadkeep's default."
            )
    elif args:
        content = "Usage: /evaluator-prompt [init]"
    elif has_evaluator_prompt_override(workspace):
        content = (
            "Heartbeat evaluator prompt: custom for this workspace\n\n"
            f"- Path: `{display_path}`\n"
            "- Delete or empty this file to return to Threadkeep's default."
        )
    else:
        content = (
            "Heartbeat evaluator prompt: Threadkeep default\n\n"
            f"- Editable file: `{display_path}`\n"
            "- Run `/evaluator-prompt init` to create an editable copy."
        )

    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=content,
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


def _format_dream_no_input_message() -> str:
    return "\n".join([
        "Dream has no conversation history to process yet.",
        "",
        "Dream reads new entries from `memory/history.jsonl` after the current Dream cursor.",
        (
            "Short chats only reach that file after token compaction or idle auto-compact, "
            "so a fresh or short WebUI chat may leave Dream with no input."
        ),
        "",
        "Next steps:",
        "- Enable `agents.defaults.idleCompactAfterMinutes` so completed chats become Dream input automatically.",
        "- Compact the current chat into memory once that manual action is available.",
        "- If you expected history to exist, check whether `memory/history.jsonl` has new entries after the Dream cursor.",
        "- Use `/dream-prompt` to see or change how Dream organizes memory.",
    ])


def _format_dream_run_log(runs: list[dict[str, Any]]) -> str:
    """把 ``memory_dream_runs`` 的行渲染成 ``/dream-log`` 的输出。

    计数来自真实写入决策（writer 的 outcome），不是 Dream 的自述——Dream 的
    总结只能引用工具调用成功证实的修改（dream.md 的验证纪律）。
    """
    lines = [
        "## Dream 整理记录",
        "",
        "最近的记忆整理批次（新的在前）：",
        "",
    ]
    for run in runs:
        lines.append(
            f"- {run['started_at']} [{run['status']}] "
            f"来源 {run['trigger'] or '未知'}｜"
            f"新增 {run['added']} / 更新 {run['updated']} / "
            f"删除 {run['deleted']} / 跳过 {run['skipped']}"
            + (f"｜{run['error']}" if run["error"] else "")
        )
    lines.extend([
        "",
        "Dream 的产出全部写进记忆库（memories 表），不再直接改记忆文件。",
        "要撤销某条记忆，在记忆面板删除它，或让模型调用 memory_delete。",
    ])
    return "\n".join(lines)


async def cmd_dream_log(ctx: CommandContext) -> OutboundMessage:
    """Show what recent Dream runs changed.

    Counts come from the ``memory_dream_runs`` audit table, fed by the writer's
    real decisions — not by Dream's own narrative.
    """
    store = ctx.loop.consolidator.store

    if store.get_last_dream_cursor() == 0:
        msg = (
            "Dream has not run yet. Run `/dream`, or wait for the next scheduled Dream cycle.\n\n"
            "Use `/dream-prompt` to see or change how Dream organizes memory."
        )
        return OutboundMessage(
            channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
            content=msg, metadata={"render_as": "text"},
        )

    runs = store.recent_dream_runs(limit=10)
    if not runs:
        content = (
            "Dream 还没有留下整理记录。\n\n"
            "Dream 的产出写进记忆库后，会在这里显示新增/更新/删除条数。"
        )
    else:
        content = _format_dream_run_log(runs)

    return OutboundMessage(
        channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
        content=content, metadata={"render_as": "text"},
    )


async def cmd_dream_restore(ctx: CommandContext) -> OutboundMessage:
    """Dream no longer edits memory files, so there is no file version to rewind.

    Dream's output lands in the ``memories`` table, where each record carries its
    own ``superseded_by`` chain. Undoing a change therefore means removing the
    specific record (memory panel or ``memory_delete``), not rewinding a commit.
    """
    content = (
        "## Dream 回滚已改为按条删除\n\n"
        "Dream 现在只往记忆库写记录，不再改 MEMORY.md / USER.md 这类文件，"
        "因此没有可以回滚的文件版本。\n\n"
        "- 想撤掉某条记忆：在「设置 → 记忆」面板里删除它，下次整理后投影文件会同步消失；\n"
        "- 想撤掉一批：让模型调用 memory_delete（会先预览再确认）；\n"
        "- 想看某次整理改了什么：/dream-log。\n"
    )
    return OutboundMessage(
        channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
        content=content, metadata={"render_as": "text"},
    )


_REVIEW_APPLY_ARGS = frozenset({"同意", "通过", "确认", "apply", "fix", "reviewed", "--apply"})
_REVIEW_CONSOLIDATE_ARGS = frozenset({"盘账", "整理", "consolidate", "--consolidate"})
_REVIEW_DRY_RUN_ARGS = frozenset({"预演", "dry-run", "dry_run", "dryrun", "preview"})


def _consolidate_text(report: Any, *, dry_run: bool) -> str:
    lines = ["## 记忆盘账" + ("（预演，未落库）" if dry_run else ""), ""]
    lines.append(report.summary())
    if dry_run:
        if report.merged_preview:
            lines.extend(["", "### 将合并", ""])
            for item in report.merged_preview:
                content = item["content"].strip().replace("\n", " ")
                lines.append(
                    f"- 并入 1 组：{content[:60]}…（重复 {len(item.get('duplicate_ids', []))} 条）"
                )
        if report.archived_preview:
            lines.extend(["", "### 将归档（可恢复）", ""])
            for item in report.archived_preview:
                content = item["content"].strip().replace("\n", " ")
                lines.append(f"- [{item['type']}] {content[:60]}…")
        if not report.merged_preview and not report.archived_preview:
            lines.append("预演结果：本次没有会合并或归档的条目。")
        lines.extend(["", "确认无误后发送 `/审查记忆 盘账` 正式执行。"])
    else:
        changes = getattr(report, "changes", []) or []
        merges = [c for c in changes if c["action"] == "merge"]
        archives = [c for c in changes if c["action"] == "archive"]
        if merges or archives:
            lines.extend(["", "### 本次变更", ""])
            if merges:
                lines.append(f"- 合并去重 {len(merges)} 条（重复项并入保留项，可追溯）")
                for c in merges[:5]:
                    lines.append(f"  · {c['summary'][:50]}…")
            if archives:
                lines.append(f"- 归档 {len(archives)} 条（长期未用且到期，可在记忆面板恢复）")
                for c in archives[:5]:
                    lines.append(f"  · {c['summary'][:50]}…")
        else:
            lines.append("本次没有合并或归档的变更。")
        lines.extend(["", "变更明细可在「设置 → 记忆」查看。"])
    return "\n".join(lines)


def _review_memory_text(summary: dict[str, Any], due_items: list[dict[str, Any]],
                        applied: int | None) -> str:
    lines = ["## 记忆审查", ""]
    lines.append(
        f"共 {summary['total']} 条记忆：活跃 {summary['active']} / 已归档 {summary['archived']} / "
        f"到期待复核 {summary['due']}"
    )
    if due_items:
        lines.extend(["", "### 到期待复核", ""])
        for item in due_items:
            content = item["content"].strip().replace("\n", " ")
            if len(content) > 80:
                content = content[:80] + "…"
            lines.append(f"- [{item['type']}] {content}")
        if applied is None:
            lines.extend([
                "",
                "复核只做「确认仍有效」：把它们的复核期排到下一个周期，不改内容。",
                "发送 `/审查记忆 同意` 即可对以上全部条目确认通过。",
            ])
    else:
        lines.extend(["", "没有到期待复核的记忆。"])
    if applied is not None:
        lines.extend(["", f"已复核 {applied} 条，复核期已排到下一个周期。"])
    lines.append("")
    lines.append("想逐条处理：设置 → 记忆面板，或让模型调用 memory_* 工具。")
    lines.append("想真正合并重复/归档长期未用的：`/审查记忆 盘账`（先 `/审查记忆 盘账 预演` 看会发生什么）。")
    return "\n".join(lines)


async def cmd_review_memory(ctx: CommandContext) -> OutboundMessage:
    """对当前工作区记忆做一次人工审查（默认只读，带“同意”才批量复核）。"""
    from datetime import datetime, timezone

    from threadkeep.memory.decay import mark_reviewed, review_due
    from threadkeep.memory.repository import get_memory
    from threadkeep.webui.memory_api import list_memories_payload, memory_payload

    args = ctx.args.strip().lower()
    apply = args in _REVIEW_APPLY_ARGS

    services = ctx.loop._memory_services_for_tools()
    if services is None:
        content = "记忆服务不可用：可能未开启记忆总开关，或本工作区没有记忆库。"
        return OutboundMessage(
            channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
            content=content, metadata={"render_as": "text"},
        )

    # /审查记忆 盘账 [预演] —— 真跑一次全库盘账（合并/衰减/归档）。
    tokens = set(args.split())
    if tokens & _REVIEW_CONSOLIDATE_ARGS:
        from threadkeep.memory.decay import run_consolidation

        dry_run = bool(tokens & _REVIEW_DRY_RUN_ARGS)
        report = run_consolidation(
            services.database,
            workspace_id=services.workspace_id,
            dry_run=dry_run,
            trigger="manual_cmd",
        )
        if not dry_run:
            try:
                from threadkeep.webui.memory_api import refresh_memory_md

                refresh_memory_md(services)
            except Exception:  # noqa: BLE001 - 派生文件刷新失败不影响回执
                pass
        content = _consolidate_text(report, dry_run=dry_run)
        return OutboundMessage(
            channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
            content=content, metadata={"render_as": "text"},
        )

    listing = list_memories_payload(services)
    items = listing["items"]
    now = datetime.now(timezone.utc)

    all_rows = []
    with services.database.connect() as conn:
        for item in items:
            row = get_memory(conn, item["id"])
            if row is not None:
                all_rows.append(row)

    active = [m for m in all_rows if not m.expires_at]
    archived = [m for m in all_rows if m.expires_at]
    due_rows = [m for m in active if review_due(m, now=now)]
    due_payload = [memory_payload(m) for m in due_rows]

    applied: int | None = None
    if apply and due_rows:
        applied = 0
        with services.database.connect() as conn:
            for m in due_rows:
                if mark_reviewed(conn, m.id, now=now.isoformat()):
                    applied += 1
        # 复核会改排序，派生文件需要跟上；失败不影响回执
        try:
            from threadkeep.webui.memory_api import refresh_memory_md

            refresh_memory_md(services)
        except Exception:  # noqa: BLE001
            pass
    elif apply:
        applied = 0

    summary = {
        "total": len(all_rows),
        "active": len(active),
        "archived": len(archived),
        "due": len(due_rows),
    }
    content = _review_memory_text(summary, due_payload, applied)
    return OutboundMessage(
        channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
        content=content, metadata={"render_as": "text"},
    )


_HISTORY_DEFAULT_COUNT = 10
_HISTORY_MAX_COUNT = 50
_HISTORY_MAX_CONTENT_CHARS = 200


def _format_history_message(msg: dict[str, Any]) -> str | None:
    """Format a single history message for display. Returns None to skip."""
    role = msg.get("role")
    if role not in ("user", "assistant"):
        return None
    content = msg.get("content") or ""
    if isinstance(content, list):
        parts = [
            text
            for block in cast(list[object], content)
            if (item := cast(dict[str, Any], block) if isinstance(block, dict) else None)
            and item.get("type") == "text"
            and isinstance(text := item.get("text"), str)
        ]
        content = " ".join(parts)
    content = str(content).strip()
    if not content:
        return None
    if len(content) > _HISTORY_MAX_CONTENT_CHARS:
        content = content[:_HISTORY_MAX_CONTENT_CHARS] + "…"
    label = "👤 You" if role == "user" else "🤖 Bot"
    return f"{label}: {content}"


async def cmd_history(ctx: CommandContext) -> OutboundMessage:
    """Show the last N messages of the current session (default 10, max 50).

    Usage: /history [count]
    """
    count = _HISTORY_DEFAULT_COUNT
    if ctx.args.strip():
        try:
            count = max(1, min(int(ctx.args.strip()), _HISTORY_MAX_COUNT))
        except ValueError:
            return OutboundMessage(
                channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
                content="Usage: /history [count] — e.g. /history 5 (default: 10, max: 50)",
                metadata=dict(ctx.msg.metadata or {}),
            )

    session = ctx.session or ctx.loop.sessions.get_or_create(ctx.key)
    history = session.get_history(max_messages=0, include_runtime_context=False)
    visible = [_format_history_message(m) for m in history]
    visible = [m for m in visible if m is not None]
    recent = visible[-count:]

    if not recent:
        return OutboundMessage(
            channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
            content="No conversation history yet.",
            metadata=dict(ctx.msg.metadata or {}),
        )

    header = f"Last {len(recent)} message(s):\n"
    return OutboundMessage(
        channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
        content=header + "\n".join(recent),
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


async def cmd_goal(ctx: CommandContext) -> OutboundMessage | None:
    """Mark this turn as an explicit sustained-goal request."""
    from threadkeep.agent.goal_permission import goal_mutation_permission

    goal = ctx.args.strip()
    if not goal:
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content="Usage: /goal <long-running task description>",
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )
    if ctx.session is None:
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content=(
                "A task is already running for this chat. "
                "Use `/stop` first, then send `/goal <long-running task description>` again."
            ),
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )
    if not ctx.is_user_turn:
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content="Goal mode can only be started by a user `/goal <task>` command.",
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )

    ctx.turn_scopes.append(goal_mutation_permission(True))
    ctx.msg.metadata = {
        **dict(ctx.msg.metadata or {}),
        "original_command": "/goal",
        "original_content": ctx.raw,
        "goal_requested": True,
        "goal_started_at": time.time(),
    }
    ctx.msg.content = ctx.raw
    return None


async def cmd_plan(ctx: CommandContext) -> OutboundMessage | None:
    """Rewrite this turn into a plan-first request for the agent."""
    task = ctx.args.strip()
    if not task:
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content="Usage: /plan <task description>",
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )
    if ctx.session is None:
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content=(
                "A task is already running for this chat. "
                "Use `/stop` first, then send `/plan <task description>` again."
            ),
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )
    if not ctx.is_user_turn:
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content="Plan mode can only be started by a user `/plan <task>` command.",
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )

    ctx.msg.metadata = {
        **dict(ctx.msg.metadata or {}),
        "original_command": "/plan",
        "original_content": ctx.raw,
        "plan_requested": True,
    }
    ctx.msg.content = (
        "[Plan mode] Before doing any work, reply with a step-by-step execution plan "
        "for the task below: intended outcome, ordered steps, risks, and how the result "
        "will be verified. Do not modify files or run commands in this turn.\n"
        f"Task: {task}"
    )
    return None


FEEDBACK_CONFIRMATION = "已记录反馈，谢谢！"
#: Upper bound for one ``/feedback`` entry. Rotation of ``feedback.jsonl`` is not
#: implemented this round and is tracked as a follow-up.
_FEEDBACK_MAX_CHARS = 4000
FEEDBACK_TOO_LONG = "反馈内容过长（单条上限 4000 字符），请精简后重试。"


def _feedback_session_key(ctx: CommandContext) -> str:
    from threadkeep.session.keys import UNIFIED_SESSION_KEY

    if ctx.key == UNIFIED_SESSION_KEY:
        return ctx.msg.session_key
    return ctx.key


def _existing_session_feedbacks(ctx: CommandContext) -> list[Any]:
    """Read prior feedback entries from the live session or the metadata store."""
    if ctx.session is not None:
        container: Any = ctx.session.metadata
    else:
        snapshot = ctx.loop.sessions.read_session_metadata(ctx.key)
        container = snapshot.get("metadata") if isinstance(snapshot, dict) else None
    if isinstance(container, dict):
        existing = cast(dict[str, Any], container).get("feedbacks")
    else:
        existing = None
    if isinstance(existing, list):
        return list(cast(list[Any], existing))
    return []


async def cmd_feedback(ctx: CommandContext) -> OutboundMessage:
    """Record a user feedback entry for the current session.

    Usage: /feedback <text>
    """
    text = ctx.args.strip()
    if not text:
        return OutboundMessage(
            channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
            content="Usage: /feedback <text>",
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )
    if len(text) > _FEEDBACK_MAX_CHARS:
        return OutboundMessage(
            channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
            content=FEEDBACK_TOO_LONG,
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )

    from threadkeep.config.paths import get_data_dir

    entry = {"ts": time.time(), "session_key": _feedback_session_key(ctx), "text": text}
    feedback_path = get_data_dir() / "feedback.jsonl"
    try:
        with open(feedback_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        logger.exception("feedback: failed to append {}", feedback_path)
        return OutboundMessage(
            channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
            content="反馈记录失败，请稍后重试。",
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )

    feedbacks = _existing_session_feedbacks(ctx)
    feedbacks.append(entry)
    try:
        ctx.loop.sessions.update_session_metadata(ctx.key, {"feedbacks": feedbacks})
    except Exception:
        logger.exception("feedback: failed to update session metadata for {}", ctx.key)
    if ctx.session is not None:
        ctx.session.metadata["feedbacks"] = feedbacks

    return OutboundMessage(
        channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
        content=FEEDBACK_CONFIRMATION,
        metadata=dict(ctx.msg.metadata or {}),
    )


async def cmd_pairing(ctx: CommandContext) -> OutboundMessage:
    """List, approve, deny or revoke pairing requests."""
    from threadkeep.pairing import PAIRING_COMMAND_META_KEY, handle_pairing_command

    reply = handle_pairing_command(ctx.msg.channel, ctx.args)
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=reply,
        metadata={PAIRING_COMMAND_META_KEY: True},
    )


async def cmd_skill(ctx: CommandContext) -> OutboundMessage:
    """List all enabled skills (name and description only)."""
    loop = ctx.loop
    skills = loop.context.skills.list_skills(filter_unavailable=False)
    if not skills:
        content = "No skills available."
    else:
        lines = [f"Available skills ({len(skills)}):", ""]
        for entry in skills:
            desc = loop.context.skills.get_skill_description(entry["name"])
            lines.append(f"- **{entry['name']}** — {desc}")
        content = "\n".join(lines)
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=content,
        metadata=dict(ctx.msg.metadata or {}),
    )


async def cmd_trigger(ctx: CommandContext) -> OutboundMessage:
    """Create a local trigger bound to the current session."""
    name = ctx.args.strip()
    if not name:
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content=(
                "Usage: /trigger <name>\n\n"
                "Create a named local trigger bound to this chat session."
            ),
            metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
        )

    from threadkeep.triggers.local_store import LocalTriggerStore

    loop = ctx.loop
    store = loop.local_trigger_store
    if store is None:
        store = LocalTriggerStore(loop.workspace)

    from threadkeep.session.keys import UNIFIED_SESSION_KEY

    session_key = (
        ctx.msg.session_key
        if ctx.key == UNIFIED_SESSION_KEY
        else ctx.key
    )
    trigger = store.create(
        name=name,
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        session_key=session_key,
        sender_id="trigger",
        origin_metadata=dict(ctx.msg.metadata or {}),
    )
    command = f'threadkeep trigger {trigger.id} "message"'
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=(
            f"Trigger created: {trigger.name}\n"
            f"ID: {trigger.id}\n\n"
            f"Command:\n{command}"
        ),
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )

async def cmd_help(ctx: CommandContext) -> OutboundMessage:
    """Return available slash commands."""
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=build_help_text(),
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


async def cmd_user_shell(ctx: CommandContext) -> OutboundMessage:
    """Run a trusted local ``!command`` through Threadkeep's exec policy."""
    metadata = dict(ctx.msg.metadata or {})
    if (
        ctx.msg.channel != "websocket"
        or metadata.get("webui") is not True
        or metadata.get(INBOUND_META_USER_SHELL) is not True
    ):
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content="Shell commands are only available from a trusted local client.",
            metadata={**metadata, "render_as": "text"},
        )
    if not ctx.args.strip():
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content="Type a command after `!`, for example `!pwd`.",
            metadata={**metadata, "render_as": "text"},
        )
    return await ctx.loop.execute_user_shell_command(ctx)


def build_help_text() -> str:
    """Build canonical help text shared across channels."""
    lines = ["Threadkeep commands:"]
    for spec in BUILTIN_COMMAND_SPECS:
        command = spec.command
        if spec.arg_hint:
            command = f"{command} {spec.arg_hint}"
        lines.append(f"{command} — {spec.description}")
    return "\n".join(lines)


def register_builtin_commands(router: CommandRouter) -> None:
    """Register the default set of slash commands."""
    router.priority("/stop", cmd_stop)
    router.priority("/restart", cmd_restart)
    router.priority("/status", cmd_status)
    router.exact("/new", cmd_new)
    router.exact("/compact", cmd_compact)
    router.exact("/status", cmd_status)
    router.exact("/model", cmd_model)
    router.prefix("/model ", cmd_model)
    router.exact("/history", cmd_history)
    router.prefix("/history ", cmd_history)
    router.exact("/goal", cmd_goal)
    router.prefix("/goal ", cmd_goal)
    router.exact("/plan", cmd_plan)
    router.prefix("/plan ", cmd_plan)
    router.exact("/feedback", cmd_feedback)
    router.prefix("/feedback ", cmd_feedback)
    router.exact("/trigger", cmd_trigger)
    router.prefix("/trigger ", cmd_trigger)
    router.exact("/dream", cmd_dream)
    router.exact("/dream-log", cmd_dream_log)
    router.prefix("/dream-log ", cmd_dream_log)
    router.exact("/dream-restore", cmd_dream_restore)
    router.prefix("/dream-restore ", cmd_dream_restore)
    router.exact("/dream-prompt", cmd_dream_prompt)
    router.prefix("/dream-prompt ", cmd_dream_prompt)
    router.exact("/审查记忆", cmd_review_memory)
    router.prefix("/审查记忆 ", cmd_review_memory)
    router.exact("/evaluator-prompt", cmd_evaluator_prompt)
    router.prefix("/evaluator-prompt ", cmd_evaluator_prompt)
    router.exact("/skill", cmd_skill)
    router.exact("/help", cmd_help)
    router.exact("/pairing", cmd_pairing)
    router.prefix("/pairing ", cmd_pairing)
    router.exact(USER_SHELL_COMMAND, cmd_user_shell)
    router.prefix(f"{USER_SHELL_COMMAND} ", cmd_user_shell)
