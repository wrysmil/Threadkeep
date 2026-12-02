"""Agent loop: the core processing engine."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import os
import time
import weakref
from collections.abc import Coroutine, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, nullcontext, suppress
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, auto
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, TypeVar, cast

from loguru import logger

from nanobot.agent import context as agent_context
from nanobot.agent import model_presets as preset_helpers
from nanobot.agent.autocompact import AutoCompact
from nanobot.agent.automation_turns import publish_next_deferred_turn
from nanobot.agent.context import ContextBuilder, PersistedPromptContextResolver, TranscriptInput
from nanobot.agent.cron_turns import CronTurnCoordinator
from nanobot.agent.hook import AgentHook, AgentTurnHookContext, AgentTurnHookFactory
from nanobot.agent.memory import Consolidator
from nanobot.agent.model_runtime import ModelRuntimeResolver
from nanobot.agent.runner import (
    _MAX_INJECTIONS_PER_TURN,
    AgentRunner,
    AgentRunResult,
    AgentRunSpec,
)
from nanobot.agent.subagent import SubagentManager
from nanobot.agent.tools.context import (
    RequestContext,
    bind_request_context,
    current_request_context,
    reset_request_context,
)
from nanobot.agent.tools.exec_session import ExecSessionManager
from nanobot.agent.tools.file_state import FileStateStore, bind_file_states, reset_file_states
from nanobot.agent.tools.message import capture_message_deliveries
from nanobot.agent.tools.project_documents import (
    PROJECT_DOCUMENT_STATE,
    PROJECT_DOCUMENT_TOOL_NAMES,
    ProjectDocumentTurnState,
)
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.agent.tools.runtime_control import AgentRuntimeControl
from nanobot.agent.turn_delivery import (
    TurnDelivery,
    TurnDeliveryFactory,
)
from nanobot.agent.turn_delivery import TurnRoute as TurnRoute
from nanobot.agent.turn_hooks import AgentTurnHookSpec, build_agent_turn_hook
from nanobot.agents.catalog import DEFAULT_MAIN_AGENT_ID
from nanobot.agents.runtime import (
    AGENT_PROFILE_METADATA_KEY,
    AgentProfileRuntime,
    ResolvedAgent,
    profile_role_section,
)
from nanobot.bus.events import INBOUND_META_USER_SHELL, InboundMessage, OutboundMessage
from nanobot.bus.outbound_events import (
    StreamDeltaEvent,
    StreamedResponseEvent,
    StreamEndEvent,
)
from nanobot.bus.queue import MessageBus
from nanobot.command import CommandContext, CommandRouter, register_builtin_commands
from nanobot.command.router import normalize_command_text
from nanobot.config.schema import AgentDefaults, ModelPresetConfig
from nanobot.events import NO_EVENTS, AgentEvent, EventSink
from nanobot.llm_usage.context import source_from_request
from nanobot.memory.provenance import memory_visibility_ids, memory_workspace_id
from nanobot.providers.base import LLMProvider, LLMUsage, ProviderConversationState
from nanobot.providers.factory import ProviderSnapshot
from nanobot.runtime_context import (
    RUNTIME_CONTEXT_HISTORY_META,
    RUNTIME_CONTEXT_MESSAGE_META,
    RuntimeContextBlock,
    RuntimeContextProvider,
    append_runtime_context,
    resolve_runtime_context,
    runtime_context_blocks_from_metadata,
)
from nanobot.security.workspace_access import (
    WORKSPACE_SCOPE_METADATA_KEY,
    WorkspaceScopeResolver,
    bind_workspace_scope,
    reset_workspace_scope,
)
from nanobot.session import turn_continuation
from nanobot.session.automation_turns import automation_history_overrides
from nanobot.session.goal_state import (
    goal_state_runtime_lines,
    runner_wall_llm_timeout_s,
)
from nanobot.session.history_visibility import HIDDEN_HISTORY_META
from nanobot.session.keys import UNIFIED_SESSION_KEY, remember_last_channel
from nanobot.session.labels import session_label, session_label_suffix
from nanobot.session.manager import SESSION_CACHE_MAX_SIZE, Session, SessionManager
from nanobot.session.model_selection import (
    SESSION_MODEL_PRESET_METADATA_KEY,
    model_preset_from_metadata,
    reasoning_effort_from_metadata,
)
from nanobot.session.recovery import (
    PENDING_FOLLOWUP_ID_KEY,
    RECOVERY_INBOUND_METADATA_KEY,
    RecoveryAdmission,
    acknowledge_pending_followups,
    record_pending_followup,
    restore_pending_interruption,
    restore_runtime_checkpoint,
)
from nanobot.session.summary import (
    SUMMARY_CONTINUATION_TEXT,
    SessionSummary,
    SessionSummaryCheckpoint,
)
from nanobot.subagent_executions import ExecutionRepository, WriterBusy
from nanobot.teams.binding import persist_message_binding
from nanobot.teams.leader import LeaderTurnContext, build_leader_registry, resolve_leader_runtime
from nanobot.triggers.local_turns import LocalTriggerTurnCoordinator
from nanobot.utils.cancellation import task_is_cancelling
from nanobot.utils.document import reference_non_image_attachments
from nanobot.utils.helpers import image_placeholder_text
from nanobot.utils.helpers import truncate_text as truncate_text_fn
from nanobot.utils.llm_runtime import LLMRuntime
from nanobot.utils.progress_events import output_events
from nanobot.utils.runtime import (
    EMPTY_FINAL_RESPONSE_MESSAGE,
)

if TYPE_CHECKING:
    from nanobot.config.schema import (
        ChannelsConfig,
        Config,
        KnowledgeConfig,
        ProviderConfig,
        ToolsConfig,
    )
    from nanobot.cron.service import CronService
    from nanobot.memory.database import MemoryDatabase
    from nanobot.memory.project_documents import ProjectDocumentService
    from nanobot.triggers.local_store import LocalTriggerStore
    from nanobot.webui.memory_services import MemoryServices

_T = TypeVar("_T")
_SUBAGENT_PROVIDER_TASK_META = "subagent_provider_task_id"
# 会话上「实际执行过的团队」（``团队 id @ 修订``）。只在 Team 回合写入；与选定绑定分开，
# 见 ``AgentLoop._stamp_team_revision``。
_TEAM_REVISION_METADATA_KEY = "teamAppliedSignature"


def _has_explicit_workspace_scope(
    message_metadata: dict[str, Any] | None,
    session_metadata: dict[str, Any] | None,
) -> bool:
    """消息或会话里是否带了**显式**的工作区作用域。

    「显式」= 携带 ``workspace_scope.project_path``；没有显式作用域时，
    ``WorkspaceScopeResolver.for_turn`` 会回退到默认执行目录，而默认执行目录
    不是记忆归属（D3：没有工作区的会话只见全局记忆）。
    """
    for source in (message_metadata, session_metadata):
        if not isinstance(source, dict):
            continue
        scope = source.get("workspace_scope")
        if not isinstance(scope, dict):
            continue
        project_path = scope.get("project_path")
        if isinstance(project_path, str) and project_path:
            return True
    return False


def _team_signature(team: LeaderTurnContext) -> str:
    return f"{team.team_id}@{team.team_revision}"
_SUBAGENT_TERMINAL_WAIT_SECONDS = 300.0
# Workspace label for the SQLite memory store, matching the WebUI gateway
# (``nanobot/webui/gateway_services.py`` uses the same literal).
_MEMORY_WORKSPACE_ID = "default"


class TurnKind(Enum):
    USER = auto()
    SYSTEM = auto()


@dataclass
class TurnContext:
    msg: InboundMessage
    session_key: str
    turn_id: str
    runtime: LLMRuntime | None
    kind: TurnKind
    delivery: TurnDelivery
    original_user_text: str | None = None
    session: Session | None = None

    history: list[dict[str, Any]] = field(default_factory=list)
    transcript_input: TranscriptInput | None = None
    provider_state: ProviderConversationState | None = field(default=None, repr=False)
    request_context: RequestContext | None = None
    runtime_context_blocks: list[RuntimeContextBlock] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)

    final_content: str | None = None
    all_messages: list[dict[str, Any]] = field(default_factory=list)
    stop_reason: str = ""
    failure_error_kind: str | None = None
    streamed_content: bool = False
    # Phase 3 Layer 4 Active Retrieval (T-13): pre-computed retrieval block
    # produced in ``_build_turn`` and forwarded into the ``transcript_builder``
    # partial. Empty string when disabled / engine missing / query gated.
    pending_retrieved_memory_section: str = ""

    # Working Memory: ``_build_turn`` 里门控求值后的注入块，逐层透传给
    # ``build_system_prompt``。门控在 loop 侧做完，builder 侧只判空。
    pending_working_memory_section: str = ""

    input_persisted_early: bool = False
    save_skip: int = 0

    outbound: OutboundMessage | None = None
    suppress_response: bool = False
    langfuse_trace_id: str | None = None

    events: EventSink = NO_EVENTS
    streaming: bool = False
    on_runtime_admitted: Callable[[LLMRuntime], Awaitable[None]] | None = None

    pending_queue: asyncio.Queue[InboundMessage] | None = None
    pending_summary: SessionSummary | None = None
    summary_checkpoint: SessionSummaryCheckpoint | None = None
    provider_compaction_applied: bool = False

    ephemeral: bool = False
    run_extra_hooks_for_ephemeral: bool = False
    hooks: list[AgentHook] = field(default_factory=list)
    hook_factories: list[AgentTurnHookFactory] = field(default_factory=list)
    turn_scopes: list[AbstractContextManager[Any]] = field(default_factory=list)
    tools: ToolRegistry | None = None
    # Team Leader 回合的不可变装配输入；普通聊天恒为 None。由 ``_restore_turn`` 从
    # ``team_context_provider`` 取一次，之后本回合只读。
    team: LeaderTurnContext | None = None
    # 本轮接管的主 Agent（``@agent`` 或默认 commander）。团队回合优先，恒为 None。
    # 由 ``_build_turn`` 解析一次：提示词、技能裁剪、工具白名单与模型都读这一份。
    agent: ResolvedAgent | None = None

    turn_wall_started_at: float = field(default_factory=time.time)
    visible_run_started_at: float | None = None
    turn_latency_ms: int | None = None
    usage: LLMUsage | None = None

    def require_runtime(self) -> LLMRuntime:
        """Return the runtime established by the BUILD stage."""
        if self.runtime is None:
            raise RuntimeError("turn runtime is not initialized; BUILD must run before this stage")
        return self.runtime

    def require_session(self) -> Session:
        """Return the session established by the RESTORE stage."""
        if self.session is None:
            raise RuntimeError("turn session is not initialized; RESTORE must run before this stage")
        return self.session


class AgentLoop:
    """
    The agent loop is the core processing engine.

    It:
    1. Receives messages from the bus
    2. Builds context with history, memory, skills
    3. Calls the LLM
    4. Executes tool calls
    5. Sends responses back
    """

    @property
    def tool_names(self) -> list[str]:
        return self.tools.tool_names

    @property
    def provider(self) -> LLMProvider:
        """Provider selected for future turn admissions."""
        return self.runtime_resolver.runtime.provider

    @property
    def model(self) -> str:
        """Model selected for future turn admissions."""
        return self.runtime_resolver.runtime.model

    @staticmethod
    def _build_execution_ledger(
        workspace: Path,
        channels_config: object | None,
    ) -> ExecutionRepository | None:
        """Open the workspace execution ledger only when the WebUI channel exists."""
        websocket_config: object | None
        if isinstance(channels_config, Mapping):
            websocket_config = cast(Mapping[str, Any], channels_config).get("websocket")
        else:
            websocket_config = getattr(channels_config, "websocket", None)
        if websocket_config is None:
            if channels_config is None:
                return None
            try:
                from nanobot.channels.registry import channel_default_enabled

                if not channel_default_enabled("websocket"):
                    return None
            except Exception:
                return None
        if isinstance(websocket_config, Mapping):
            enabled = cast(Mapping[str, Any], websocket_config).get("enabled", True)
            if not bool(enabled):
                return None
        elif not bool(getattr(websocket_config, "enabled", True)):
            return None
        try:
            return ExecutionRepository(workspace)
        except WriterBusy:
            logger.warning(
                "subagent execution writer is busy for workspace {}; observability disabled",
                workspace,
            )
            return None
        except Exception:
            logger.exception("subagent execution ledger unavailable for workspace {}", workspace)
            return None

    async def _publish_subagent_execution_event(self, event: Any) -> None:
        """Best-effort bridge from ledger events to the WebUI outbound bus."""
        from nanobot.subagent_executions.events import project_execution_event
        from nanobot.webui.outbound_wire import SubagentExecutionWireEvent

        data = project_execution_event(event)
        if data is None:
            return
        await self.bus.publish_event(
            SubagentExecutionWireEvent(data=data),
            channel="websocket",
            chat_id=event.chat_id,
        )

    async def _close_execution_ledger(self) -> None:
        ledger = getattr(self, "execution_ledger", None)
        if ledger is not None:
            ledger.close()

    @property
    def context_window_tokens(self) -> int:
        """Context limit selected for future turn admissions."""
        return self.runtime_resolver.runtime.context_window_tokens

    @property
    def model_presets(self) -> Mapping[str, ModelPresetConfig]:
        """Configured model presets exposed for selection and display."""
        return self.runtime_resolver.model_presets

    @property
    def model_preset(self) -> str | None:
        return self.runtime_resolver.model_preset

    @property
    def memory_extractor_provider(self) -> Callable[[str], Any] | None:
        """会话结束 flush 用的提取器工厂；未启用记忆抽取时为 ``None``。"""
        return self._memory_extractor_provider

    @property
    def memory_extraction_workspace_id(self) -> str:
        """与逐轮抽取同一作用域，供 ``SessionEndFlushConsumer`` 使用。"""
        return self._memory_extraction_workspace_id

    @model_preset.setter
    def model_preset(self, name: str | None) -> None:
        self.set_model_preset(name)

    def llm_runtime(self) -> LLMRuntime:
        """Resolve the immutable default used to admit the next turn."""
        previous = self.runtime_resolver.runtime
        runtime = self.runtime_resolver.admit()
        if (
            runtime.model != previous.model
            or runtime.model_preset != previous.model_preset
            or runtime.snapshot_signature != previous.snapshot_signature
        ):
            self._publish_runtime_selection(runtime)
        return runtime

    def dream_runtime(self) -> LLMRuntime | None:
        """Resolve the optional preset used for Dream without changing defaults."""
        if not self.dream_model_preset:
            return None
        return self.runtime_resolver.resolve_preset(self.dream_model_preset)

    _RUNTIME_CHECKPOINT_KEY = "runtime_checkpoint"
    _PENDING_USER_TURN_KEY = "pending_user_turn"
    _PROVIDER_STATE_CHECKPOINT_VERSION_KEY = "provider_state_checkpoint_version"
    _PROVIDER_STATE_CHECKPOINT_VERSION = "v1"

    def __init__(
        self,
        bus: MessageBus,
        provider: LLMProvider,
        workspace: Path,
        model: str | None = None,
        max_iterations: int | None = None,
        max_concurrent_subagents: int | None = None,
        context_window_tokens: int | None = None,
        max_tool_result_chars: int | None = None,
        provider_retry_mode: str = "standard",
        tool_hint_max_length: int | None = None,
        cron_service: CronService | None = None,
        restrict_to_workspace: bool = False,
        session_manager: SessionManager | None = None,
        tool_registry: ToolRegistry | None = None,
        channels_config: ChannelsConfig | None = None,
        timezone: str | None = None,
        session_ttl_minutes: int = 0,
        hooks: list[AgentHook] | None = None,
        hook_factories: list[AgentTurnHookFactory] | None = None,
        unified_session: bool = False,
        disabled_skills: list[str] | None = None,
        tools_config: ToolsConfig | None = None,
        image_generation_provider_config: ProviderConfig | None = None,
        image_generation_provider_configs: dict[str, ProviderConfig] | None = None,
        provider_snapshot_loader: Callable[..., ProviderSnapshot] | None = None,
        provider_signature: tuple[object, ...] | None = None,
        model_presets: dict[str, ModelPresetConfig] | None = None,
        preset_catalog_loader: preset_helpers.PresetCatalogLoader | None = None,
        model_preset: str | None = None,
        dream_model_preset: str | None = None,
        preset_snapshot_loader: preset_helpers.PresetSnapshotLoader | None = None,
        turn_delivery_factory: TurnDeliveryFactory | None = None,
        runtime_model_publisher: Callable[[str, str | None], None] | None = None,
        restart_mode: str = "auto",
        local_trigger_store: LocalTriggerStore | None = None,
        idle_compact_check_interval_seconds: int = 0,
        recovery_admission: RecoveryAdmission | None = None,
        memory_extraction_enabled: bool = False,
        memory_services: MemoryServices | None = None,
        active_retrieval_enabled: bool = False,
        retrieval_engine: Any | None = None,
        memory_enabled_provider: Callable[[], bool] | None = None,
        knowledge_config: KnowledgeConfig | None = None,
    ):
        from nanobot.config.schema import ToolsConfig

        _tc = tools_config or ToolsConfig()
        self._retrieval_engine = retrieval_engine
        defaults = AgentDefaults()
        self.bus = bus
        self._recovery_admission = recovery_admission
        if turn_delivery_factory is not None:
            if turn_delivery_factory.bus is not bus:
                raise ValueError("turn delivery factory must use the agent message bus")
            self.turn_delivery_factory = turn_delivery_factory
        else:
            self.turn_delivery_factory = TurnDeliveryFactory(bus)
        self.runtime_event_publisher = self.turn_delivery_factory.runtime_event_publisher
        self.channels_config = channels_config
        self.restart_mode = restart_mode
        self._runtime_model_publisher = runtime_model_publisher
        self.workspace = workspace
        initial_model = model or provider.get_default_model()
        self.max_iterations = (
            max_iterations if max_iterations is not None else defaults.max_tool_iterations
        )
        initial_context_window = (
            context_window_tokens
            if context_window_tokens is not None
            else defaults.context_window_tokens
        )
        configured_presets = model_presets or {}
        self.runtime_resolver = ModelRuntimeResolver(
            LLMRuntime.capture(
                provider,
                initial_model,
                context_window_tokens=initial_context_window,
                snapshot_signature=provider_signature,
            ),
            model_presets=configured_presets,
            preset_catalog_loader=preset_catalog_loader,
            configured_default_preset=model_preset,
            provider_snapshot_loader=provider_snapshot_loader,
            preset_snapshot_loader=preset_snapshot_loader,
        )
        self.dream_model_preset = dream_model_preset
        self.max_tool_result_chars = (
            max_tool_result_chars
            if max_tool_result_chars is not None
            else defaults.max_tool_result_chars
        )
        self.provider_retry_mode = provider_retry_mode
        self.tool_hint_max_length = (
            tool_hint_max_length if tool_hint_max_length is not None
            else defaults.tool_hint_max_length
        )
        self.tools_config = _tc
        self.web_config = _tc.web
        self.exec_config = _tc.exec
        self._image_generation_provider_configs = dict(image_generation_provider_configs or {})
        if (
            image_generation_provider_config is not None
            and "openrouter" not in self._image_generation_provider_configs
        ):
            self._image_generation_provider_configs["openrouter"] = image_generation_provider_config
        self.cron_service = cron_service
        self.local_trigger_store = local_trigger_store
        # Team Leader 每回合装配的注入点（WU-06 在 gateway 装配时接 TeamService + 调度器）。
        # 默认 None：没有注入时本 loop 永远跑普通聊天，团队代码路径一行都不执行。
        # 允许返回协程：「起一个团队运行」要写 SQLite，注入点自己决定同步还是异步。
        self.team_context_provider: (
            Callable[
                ..., LeaderTurnContext | None | Awaitable[LeaderTurnContext | None]
            ] | None
        ) = None
        # 停止一个聊天时连带停掉它的团队运行（契约 §6）；返回被停止的运行数。
        self.team_run_cancel_hook: Callable[[str], Awaitable[int]] | None = None
        self.restrict_to_workspace = restrict_to_workspace
        self.workspace_scopes = WorkspaceScopeResolver(
            default_workspace=workspace,
            default_restrict_to_workspace=restrict_to_workspace,
        )
        self._start_time = time.time()
        self._extra_hooks: list[AgentHook] = hooks or []
        self._hook_factories: list[AgentTurnHookFactory] = hook_factories or []

        self.context = ContextBuilder(
            workspace,
            timezone=timezone,
            disabled_skills=disabled_skills,
            active_retrieval_enabled=active_retrieval_enabled,
            retrieval_engine=retrieval_engine,
            memory_enabled_provider=memory_enabled_provider,
        )
        self.sessions = session_manager or SessionManager(workspace)
        # One file-read/write tracker per logical session. The tool registry is
        # shared by this loop, so tools resolve the active state via contextvars.
        self._file_state_store = FileStateStore(max_sessions=SESSION_CACHE_MAX_SIZE)
        # SessionManager owns every durable deletion entrypoint, including the
        # WebUI and fork rollback paths.  Observe that boundary once instead of
        # duplicating cleanup in each consumer.
        self.sessions.set_delete_observer(self._file_state_store.discard)
        self.tools = tool_registry if tool_registry is not None else ToolRegistry()
        self._exec_session_manager = ExecSessionManager()
        self.runner = AgentRunner()
        execution_ledger = self._build_execution_ledger(workspace, channels_config)
        self.execution_ledger = execution_ledger
        self.subagents = SubagentManager(
            workspace=workspace,
            bus=bus,
            tools_config=_tc,
            max_tool_result_chars=self.max_tool_result_chars,
            restrict_to_workspace=restrict_to_workspace,
            disabled_skills=disabled_skills,
            max_iterations=self.max_iterations,
            max_concurrent_subagents=max_concurrent_subagents,
            llm_wall_timeout_for_session=lambda sk: runner_wall_llm_timeout_s(self.sessions, sk),
            # 二期：让 spawn 能按 Agent 档案裁剪工具/技能并注入提示词。
            agent_profiles=AgentProfileRuntime(workspace),
            # 档案点了模型就得真跑那个模型。解析失败收敛成 None 交给子 Agent 判失败，
            # 不能在这里抛，也不能退化成「沿用父 runtime」。
            model_resolver=self._subagent_model_resolver,
            execution_ledger=execution_ledger,
            execution_event_sink=(
                self._publish_subagent_execution_event
                if execution_ledger is not None
                else None
            ),
        )
        self._unified_session = unified_session
        self._running = False
        self._runtime_context_providers: list[RuntimeContextProvider] = []
        self._active_tasks: dict[str, set[asyncio.Task[Any]]] = {}
        self._discarding_sessions: set[str] = set()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._close_lock = asyncio.Lock()
        self._session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        # Per-session pending queues for mid-turn message injection.
        # When a session has an active task, new messages for that session
        # are routed here instead of creating a new task.
        self._pending_queues: dict[str, asyncio.Queue[InboundMessage]] = {}
        self._preserve_inflight_turns_on_shutdown = False
        self._deferred_automation_turns: dict[str, list[InboundMessage]] = {}
        self._cron_turns = CronTurnCoordinator(
            publish_inbound=self.bus.publish_inbound,
            dispatch=self._dispatch,
            is_running=lambda: self._running,
            deferred_queues=self._deferred_automation_turns,
        )
        self._local_trigger_turns = LocalTriggerTurnCoordinator(
            publish_inbound=self.bus.publish_inbound,
            dispatch=self._dispatch,
            is_running=lambda: self._running,
            deferred_queues=self._deferred_automation_turns,
        )
        self._automation_turn_coordinators = (
            ("cron", self._cron_turns),
            ("local trigger", self._local_trigger_turns),
        )
        # NANOBOT_MAX_CONCURRENT_REQUESTS: unset or <=0 means unlimited.
        _max = int(os.environ.get("NANOBOT_MAX_CONCURRENT_REQUESTS", "0"))
        self._concurrency_gate: asyncio.Semaphore | None = (
            asyncio.Semaphore(_max) if _max > 0 else None
        )
        # Memory 装配态。读侧（工作记忆注入）与写侧（Phase 2 抽取）共用同一组
        # 判据；存放在 Consolidator 之前，因为它以 bound method 形式引用
        # ``_compute_working_memory_section``。
        self._memory_extraction_enabled = memory_extraction_enabled
        self._memory_services = memory_services
        self._project_document_service: ProjectDocumentService | None = None
        self._memory_enabled_provider = memory_enabled_provider
        self._fallback_memory_services: MemoryServices | None = None
        # 知识域装配态：只保存配置，服务在第一次用到时才构造（避免未启用时导入
        # Chroma / torch，也避免测试进程在 import / 注册期创建真实知识库目录）。
        # 只有显式传入 ``knowledge_config`` 的调用方（gateway / CLI）才算「已接线」；
        # 未接线的 loop（单测、嵌入式）永远不构造服务，工具返回「当前没有可用知识库」。
        from nanobot.config.schema import KnowledgeConfig as _KnowledgeConfig

        self.knowledge_config = (
            knowledge_config if knowledge_config is not None else _KnowledgeConfig()
        )
        self._knowledge_wired = knowledge_config is not None
        self._knowledge_service_instance: Any | None = None
        self.consolidator = Consolidator(
            store=self.context.memory,
            sessions=self.sessions,
            build_messages=self.context.build_messages,
            get_tool_definitions=self.tools.get_definitions,
            resolve_prompt_context=PersistedPromptContextResolver(
                workspace_scopes=self.workspace_scopes,
                unified_session=unified_session,
            ),
            working_memory_section_for_key=self._compute_working_memory_section,
        )
        # Phase 2 memory extraction is opt-in (plan §12): with the flag off, no
        # hook factory is registered, no deletion observer is installed and
        # AutoCompact receives no Quick Facts callback, so behaviour is identical
        # to the pre-extraction loop. Strong refs to in-flight deletion
        # extraction tasks live here so the event loop cannot GC them early.
        self._memory_extraction_tasks: set[asyncio.Task[Any]] = set()
        # API 装配需要同一 provider 构造 SessionEndFlushConsumer；未启用抽取时
        # 保持 None，端点按契约返回 503 而不是假接受。
        self._memory_extractor_provider: Callable[[str], Any] | None = None
        self._memory_extraction_workspace_id: str = "default"
        quick_facts_hook: Callable[[Session], int] | None = None
        if memory_extraction_enabled:
            quick_facts_hook = self._wire_memory_extraction(memory_services)
        self.auto_compact = AutoCompact(
            sessions=self.sessions,
            consolidator=self.consolidator,
            session_ttl_minutes=session_ttl_minutes,
            bind_events=self._idle_events,
            quick_facts_hook=quick_facts_hook,
        )
        self._idle_compact_check_interval_s = idle_compact_check_interval_seconds
        self._next_idle_compact_check_at = time.monotonic()
        if model_preset:
            self.set_model_preset(model_preset, publish_update=False)
        self._register_default_tools(provider_snapshot_loader=provider_snapshot_loader)
        self.commands = CommandRouter()
        register_builtin_commands(self.commands)

    def _resolve_memory_services(
        self,
        memory_services: MemoryServices | None,
    ) -> MemoryServices:
        """解析记忆服务：未显式传入时按工作区回退装配。

        写侧（``_wire_memory_extraction``）与读侧（``_compute_working_memory_section``）
        必须走同一个表达式，否则两边连的不是同一个库 / 同一 ``workspace_id``，
        读出来的工作记忆恒为空。

        回退实例**惰性建一次并缓存**：``for_workspace`` 会 mkdir、建锁、跑一遍
        ``replay_fallback()`` 再全量执行建表 DDL。读侧每轮调一次的话，等于每轮
        重放一遍 schema。缓存同时保证读写共用同一个 database 实例。

        只能从门控已放行的路径调用——懒建本身仍是一次建库，放在关态路径上就破坏
        了「总开关关 ⇒ 零副作用」的装配约定。
        """
        if memory_services is not None:
            return memory_services
        if self._fallback_memory_services is None:
            from nanobot.webui.memory_services import MemoryServices

            self._fallback_memory_services = MemoryServices.for_workspace(
                _MEMORY_WORKSPACE_ID,
                self.workspace,
            )
        return self._fallback_memory_services

    def _memory_write_enabled(self) -> bool:
        """记忆写入类工具的运行时门控（用户侧记忆总开关）。

        与读侧共用一个判据来源（``memory_enabled_provider``），但**不**额外要求
        ``_memory_extraction_enabled``：抽取开着与否决定「会话结束自动抽不抽」，
        不决定「用户明确要求记住时能不能写」。provider 缺失按开启处理——多数
        装配路径（CLI、测试）不注入 provider，此时默认行为应与旧版一致。
        """
        provider = self._memory_enabled_provider
        if provider is None:
            return True
        try:
            return bool(provider())
        except Exception as exc:  # noqa: BLE001 - 门控异常按关闭处理
            logger.warning(
                "memory write gate failed; treating memory tools as disabled: {!r}", exc
            )
            return False

    def _memory_services_for_tools(self) -> MemoryServices | None:
        """工具侧按需解析记忆服务；失败返回 None，由工具报错。"""
        try:
            return self._resolve_memory_services(self._memory_services)
        except Exception as exc:  # noqa: BLE001 - 记忆库不可用不该拖垮一次调用
            logger.warning("memory tools: services resolution failed: {!r}", exc)
            return None

    def _project_document_service_for_tools(self) -> ProjectDocumentService | None:
        """按需创建项目文档服务，避免关闭记忆时产生目录副作用。"""
        try:
            from nanobot.memory.project_document_scopes import registered_project_scopes
            from nanobot.memory.project_documents import ProjectDocumentService

            cached = self._project_document_service
            if cached is None:
                cached = ProjectDocumentService(self.workspace, registered_project_scopes)
                self._project_document_service = cached
            return cached
        except Exception as exc:  # noqa: BLE001 - 工具侧 fail closed
            logger.warning("project documents: service resolution failed: {!r}", exc)
            return None

    def _runtime_memory_database_for_tools(self) -> "MemoryDatabase | None":
        """运行时记忆工具与管理页共用的数据库句柄；解析失败返回 None。"""
        try:
            return self._resolve_memory_services(self._memory_services).database
        except Exception as exc:  # noqa: BLE001 - 记忆库不可用不该拖垮一次调用
            logger.warning("runtime memory: database resolution failed: {!r}", exc)
            return None

    def _runtime_memory_scope_for_tools(self) -> tuple[str, str | None]:
        """返回 (workspace_id, branch)。

        工作规则的作用域只认会话显式记录的工作区；没有归属的会话回落到
        ``default``（全局）。用户画像在存储层恒为全局，这里不区分。
        """
        ctx = current_request_context()
        session_key = ctx.session_key if ctx is not None else None
        try:
            workspace_ids = (
                self._memory_workspace_ids_for_key(session_key)
                if session_key
                else self._memory_workspace_ids_for_path(None)
            )
        except Exception as exc:  # noqa: BLE001 - 作用域解析失败按全局处理
            logger.warning("runtime memory: scope resolution failed: {!r}", exc)
            workspace_ids = ("default",)
        return workspace_ids[-1], self._current_git_branch()

    def _current_git_branch(self) -> str | None:
        """读取工作区 Git 分支；无仓库、分离 HEAD 或探测失败返回 None。

        每轮注入都会问一次，因此缓存 30 秒，避免每次对话都起一个子进程。
        """
        import time

        cached = getattr(self, "_git_branch_cache", None)
        if cached is not None and time.monotonic() - cached[0] < 30:
            return cached[1]
        branch: str | None = None
        try:
            import subprocess

            result = subprocess.run(
                ["git", "-C", str(self.workspace), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            name = result.stdout.strip()
            if result.returncode == 0 and name and name != "HEAD":
                branch = name
        except Exception:  # noqa: BLE001 - 分支探测失败按无分支处理
            branch = None
        self._git_branch_cache = (time.monotonic(), branch)
        return branch

    def _compute_runtime_memory_section(self, ctx: "TurnContext") -> str:
        """门控后拼接本轮运行时记忆；任何异常都只跳过该段。"""
        try:
            if self._memory_enabled_provider is not None and not self._memory_enabled_provider():
                return ""
            if getattr(self, "_memory_extraction_enabled", True) is False:
                return ""
            database = self._runtime_memory_database_for_tools()
            if database is None:
                return ""
            from nanobot.memory.runtime import render_runtime_memory_section

            with database.connect() as conn:
                return render_runtime_memory_section(
                    conn,
                    workspace_ids=self._memory_workspace_ids_for_turn(ctx),
                    branch=self._current_git_branch(),
                )
        except Exception as exc:  # noqa: BLE001 - 注入失败不打断对话
            logger.warning("runtime memory section failed: {!r}", exc)
            return ""

    # ---------- 知识域（RAG） ----------

    @property
    def _knowledge_tools_enabled(self) -> bool:
        """知识工具门控：已接线且 `knowledge.enabled` 为真。"""
        config = getattr(self, "knowledge_config", None)
        return bool(getattr(self, "_knowledge_wired", False)) and bool(
            getattr(config, "enabled", False)
        )

    def _knowledge_graph_tools_enabled(self) -> bool:
        """图谱工具门控：知识工具可用、`knowledge.graph.enabled` 为真且已配 uri。

        默认开启只表示允许图路；没填 uri 时图路并未接通，此时注册一个必然失败的
        工具只会污染工具列表。
        """
        config = getattr(self, "knowledge_config", None)
        graph = getattr(config, "graph", None)
        return (
            self._knowledge_tools_enabled
            and bool(getattr(graph, "enabled", False))
            and bool(str(getattr(graph, "uri", "") or "").strip())
        )

    def _knowledge_rewrite_tools_enabled(self) -> bool:
        """查询改写门控：对齐 WeKnora `conversation.enable_rewrite`，默认开启。"""
        config = getattr(self, "knowledge_config", None)
        retrieval = getattr(config, "retrieval", None)
        return self._knowledge_tools_enabled and bool(
            getattr(retrieval, "enable_rewrite", True)
        )

    @property
    def _knowledge_service(self) -> Any | None:
        """惰性知识服务单例；未接线或未启用时返回 None（不建库、不导入向量依赖）。"""
        if not self._knowledge_tools_enabled:
            return None
        if self._knowledge_service_instance is None:
            from nanobot.knowledge.service import get_knowledge_service

            self._knowledge_service_instance = get_knowledge_service(self.knowledge_config)
        return self._knowledge_service_instance

    def _knowledge_service_for_tools(self) -> Any | None:
        """工具侧 provider：构造失败退化为 None，由工具给出友好提示。"""
        try:
            return self._knowledge_service
        except Exception as exc:  # noqa: BLE001 - 知识库不可用不该拖垮一轮对话
            logger.warning("knowledge tools: service resolution failed: {!r}", exc)
            return None

    async def _start_knowledge_service(self) -> None:
        """启动知识入库 worker（幂等）；未接线 / 未启用 / 启动失败都只是跳过。"""
        if not self._knowledge_tools_enabled:
            return
        try:
            service = self._knowledge_service
            if service is not None:
                await service.start()
                logger.info("Knowledge service started")
        except Exception as exc:  # noqa: BLE001 - 启动失败不该阻止 agent loop 起来
            logger.warning("knowledge service start failed: {!r}", exc)

    async def _stop_knowledge_service(self) -> None:
        """停止知识 worker（幂等）；只停本 loop 真正构造过的实例。"""
        service = getattr(self, "_knowledge_service_instance", None)
        if service is None:
            return
        try:
            await service.stop()
        except Exception as exc:  # noqa: BLE001 - 停机阶段不让知识域拖垮整体关闭
            logger.warning("knowledge service stop failed: {!r}", exc)

    def _compute_working_memory_section(
        self,
        session_key: str,
        *,
        is_subagent: bool = False,
    ) -> str:
        """门控后取出本会话的工作记忆 markdown；不满足门控或出错时返回空串。

        门控全部在 loop 侧求值，只把最终字符串传给 ``build_system_prompt``：
        builder 是同步纯函数，读侧若把门控闭包留到那里求值，provider 抛异常
        会击穿 prompt 构建——而写侧是有 try/except 兜底的，读侧没有。

        短路顺序：
        1. 抽取总开关。注意判据是布尔标志而非 ``memory_services is not None``：
           缺 services 时 ``_wire_memory_extraction`` 会回退装配，抽取照跑，
           用后者当门会漏判。
        2. 用户记忆总开关（热切换，provider 为 None 时保持旧的常开语义）。
        3. subagent：子代理复用父 session_key，会拿到父任务焦点——独立委派的
           子任务带父任务语境是错的。
        4. dream：固化任务不该被工作记忆干扰。其 key 格式恰好查不到行是巧合
           不是设计，故显式跳过。

        同步是刻意的：``Consolidator.estimate_session_prompt_tokens`` 是同步方法，
        D5 需要同步 callable。

        Args:
            session_key: 本轮会话 key（``channel:chat_id``）。
            is_subagent: 本轮是否为 subagent turn（复用 ``_build_turn`` 的判据）。

        Returns:
            可直接注入 system prompt 的 markdown 片段；不注入时为空串。
        """
        try:
            if not self._memory_extraction_enabled:
                return ""
            if self._memory_enabled_provider is not None:
                if not self._memory_enabled_provider():
                    return ""
            if is_subagent:
                return ""
            if session_key.startswith("dream:"):
                return ""

            from nanobot.memory.repository import get_scratchpad
            from nanobot.memory.scratchpad_writer import (
                ScratchpadWriter,
                render_working_memory_markdown,
            )

            services = self._resolve_memory_services(self._memory_services)
            with services.database.connect() as conn:
                entry = get_scratchpad(
                    conn,
                    # 与写入侧同一个派生函数，保证查的是同一行。
                    ScratchpadWriter.user_id_for_key(session_key),
                    services.workspace_id,
                )
            if entry is None:
                return ""
            return render_working_memory_markdown(entry)
        except Exception:
            logger.warning(
                "Working memory read failed for session {}; "
                "system prompt will omit the Working Memory block",
                session_key,
            )
            return ""

    def _wire_memory_extraction(
        self,
        memory_services: MemoryServices | None,
    ) -> Callable[[Session], int]:
        """Wire Phase 2 memory extraction into this loop (plan §7.1, §9, §12).

        Only invoked when ``memory_extraction_enabled`` is True. Registers the
        per-turn hook factory (T0/T1/T5), the session-deletion observer (T2) and
        returns the Quick Facts callback for ``AutoCompact`` (T3).

        Every side effect here is failure-isolated: the hook factory, the
        per-turn providers and the deletion task catch their own exceptions so
        extraction failures never reach the agent main loop.

        Returns:
            ``Callable[[Session], int]`` bound to a regex-only ``MemoryExtractor``
            (Quick Facts never calls the LLM).
        """
        from nanobot.agent.hooks.memory_extraction import (
            create_memory_extraction_hook_factory,
        )
        from nanobot.memory.extractor import MemoryExtractor
        from nanobot.memory.scratchpad_writer import ScratchpadWriter

        services = self._resolve_memory_services(memory_services)
        # FIX-1 Sec-C-α：ScratchpadWriter 改为 per-session_key 闭包工厂，
        # 从 session_key（格式 ``channel:chat_id``）派生 user_id，避免跨用户串数据。
        # ``_scratchpad_writer_for_key`` 接受 ``session_key`` 返回 ``ScratchpadWriter``。
        def _scratchpad_writer_for_key(session_key: str) -> ScratchpadWriter:
            return ScratchpadWriter(
                services.database,
                user_id=ScratchpadWriter.user_id_for_key(session_key),
                workspace_id=services.workspace_id,
            )

        def _build_extractor(runtime: LLMRuntime, session_key: str) -> MemoryExtractor:
            # ``user_id`` 必须与 ``ScratchpadWriter`` 写入时同源（从 session_key
            # 派生），否则读取的是另一行，工作记忆快照恒为空。
            return MemoryExtractor(
                services.database,
                runtime,
                workspace_id=services.workspace_id,
                user_id=ScratchpadWriter.user_id_for_key(session_key),
            )

        def _runtime_for_key(session_key: str) -> LLMRuntime | None:
            """Resolve the session's LLM runtime; ``None`` degrades T5 to a warning."""
            try:
                session = self.sessions.get_or_create(session_key)
                return self.runtime_for_session(session)
            except Exception as exc:
                logger.warning(
                    "memory extraction: runtime resolution failed for session {}: {}",
                    session_key,
                    exc,
                )
                return None

        def _extractor_provider(session_key: str) -> MemoryExtractor:
            runtime = _runtime_for_key(session_key)
            return _build_extractor(
                runtime if runtime is not None else self.llm_runtime(),
                session_key,
            )

        # 暴露给 API 装配：会话结束 flush 必须与逐轮抽取共用同一 provider 与
        # workspace_id，否则批次消费键会指向另一个库/作用域。
        self._memory_extractor_provider = _extractor_provider
        self._memory_extraction_workspace_id = services.workspace_id

        def _session_label_for_key(session_key: str) -> str:
            """日志用的会话摘要：WebUI 侧边栏那一行（标题优先，空则首条用户消息）。"""
            try:
                session = self.sessions.get_or_create(session_key)
            except Exception as exc:
                logger.warning(
                    "memory extraction: session label lookup failed for {}: {}",
                    session_key,
                    exc,
                )
                return ""
            return session_label(session.messages, session.metadata)

        # Capture via locals to tolerate callers (notably existing tests) that
        # invoke ``AgentLoop(...)`` directly without passing
        # ``memory_enabled_provider`` — fallback to ``None`` so the gate stays
        # open under legacy wiring.
        _memory_enabled_provider = locals().get("memory_enabled_provider")

        self._hook_factories.append(
            create_memory_extraction_hook_factory(
                extractor_provider=_extractor_provider,
                scratchpad_writer_for_key=_scratchpad_writer_for_key,
                runtime_provider=_runtime_for_key,
                memory_enabled_provider=_memory_enabled_provider,
                label_provider=_session_label_for_key,
                workspace_scope_provider=self._memory_workspace_scope_for_context,
            )
        )

        async def _extract_on_deletion(session: Session) -> None:
            # ``recover_removed=False``: the session file is already deleted, so a
            # removed-preset fallback must not re-save and resurrect it.
            try:
                runtime = self.runtime_for_session(session, recover_removed=False)
            except Exception:
                runtime = self.llm_runtime()
            try:
                await _build_extractor(runtime, session.key).extract_session(
                    session, source="deletion"
                )
            except Exception:
                logger.warning(
                    "memory extraction failed for session {} source=deletion",
                    session.key,
                )
                return
            logger.info(
                "memory extraction finished for session {}{} source=deletion",
                session.key,
                session_label_suffix(session_label(session.messages, session.metadata)),
            )

        def _on_session_deleted(session: Session) -> None:
            """T2 observer: non-blocking, only schedules a task on the running loop."""
            try:
                from nanobot.trajectory import trajectory_service

                trajectory_service().delete_session(session.key)
            except Exception:
                logger.exception("trajectory purge failed for session {}", session.key)
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                logger.debug(
                    "memory extraction skipped on deletion: no running event loop for {}",
                    session.key,
                )
                return
            try:
                task = running.create_task(_extract_on_deletion(session))
            except Exception:
                logger.exception(
                    "memory extraction: failed to schedule deletion extraction for {}",
                    session.key,
                )
                return
            self._memory_extraction_tasks.add(task)
            task.add_done_callback(self._memory_extraction_tasks.discard)

        self.sessions.set_delete_session_observer(_on_session_deleted)

        def _extract_quick_facts(session: Session) -> int:
            """Quick Facts 回调：Session 在调用时才可得，据其 key 派生 user_id。"""
            return _build_extractor(self.llm_runtime(), session.key).extract_quick_facts(
                session
            )

        return _extract_quick_facts

    @classmethod
    def from_config(
        cls,
        config: Config,
        bus: MessageBus | None = None,
        *,
        tool_registry: ToolRegistry,
        **extra: Any,
    ) -> AgentLoop:
        """Create an AgentLoop from config with the common parameter set.

        The tool registry is caller-owned so application composition can share
        it with infrastructure such as an ``MCPProvider``.

        Extra keyword arguments are forwarded to ``AgentLoop.__init__``,
        allowing callers to override or extend the standard config-derived
        parameters (e.g. ``cron_service``, ``session_manager``).
        """
        from nanobot.providers.factory import make_provider
        from nanobot.trajectory import TrajectorySettings, configure_trajectory

        configure_trajectory(TrajectorySettings(
            enabled=config.trajectory.enabled,
            mode=config.trajectory.mode,
            retention_days=config.trajectory.retention_days,
            max_body_mb=config.trajectory.max_body_mb,
            max_run_body_mb=config.trajectory.max_run_body_mb,
        ))

        if bus is None:
            bus = MessageBus()
        defaults = config.agents.defaults
        if "session_manager" not in extra:
            data_dir = config.runtime_data_dir
            extra["session_manager"] = SessionManager(
                config.workspace_path,
                sessions_root=data_dir / "sessions" if data_dir is not None else None,
            )
        provider = extra.pop("provider", None) or make_provider(config)
        resolved = config.resolve_preset()
        model = extra.pop("model", None) or resolved.model
        context_window_tokens = extra.pop("context_window_tokens", None) or resolved.context_window_tokens
        provider_snapshot_loader = extra.pop("provider_snapshot_loader", None)
        preset_snapshot_loader = extra.pop("preset_snapshot_loader", None) or preset_helpers.make_preset_snapshot_loader(
            config,
            provider_snapshot_loader,
        )
        return cls(
            bus=bus,
            provider=provider,
            workspace=config.workspace_path,
            model=model,
            max_iterations=defaults.max_tool_iterations,
            max_concurrent_subagents=defaults.max_concurrent_subagents,
            context_window_tokens=context_window_tokens,
            max_tool_result_chars=defaults.max_tool_result_chars,
            provider_retry_mode=defaults.provider_retry_mode,
            tool_hint_max_length=defaults.tool_hint_max_length,
            restrict_to_workspace=config.tools.restrict_to_workspace,
            channels_config=config.channels,
            timezone=defaults.timezone,
            unified_session=defaults.unified_session,
            disabled_skills=defaults.disabled_skills,
            session_ttl_minutes=defaults.session_ttl_minutes,
            idle_compact_check_interval_seconds=defaults.idle_compact_check_interval_seconds,
            tools_config=config.tools,
            model_presets=preset_helpers.configured_model_presets(config),
            model_preset=defaults.model_preset,
            dream_model_preset=defaults.dream.model_override,
            restart_mode=config.gateway.restart_mode,
            provider_snapshot_loader=provider_snapshot_loader,
            preset_snapshot_loader=preset_snapshot_loader,
            tool_registry=tool_registry,
            **extra,
        )

    def _sync_subagent_runtime_limits(self) -> None:
        """Keep subagent runtime limits aligned with mutable loop settings."""
        self.subagents.max_iterations = self.max_iterations

    def invalidate_runtime_config(self) -> None:
        """Invalidate runtime config for lazy refresh at the next admission."""
        self.runtime_resolver.invalidate()

    def refresh_runtime_config(self) -> LLMRuntime:
        """Refresh runtime config now and publish the canonical selection."""
        self.runtime_resolver.invalidate()
        runtime = self.runtime_resolver.admit()
        self._publish_runtime_selection(runtime)
        return runtime

    def runtime_for_session(
        self,
        session: Session,
        *,
        recover_removed: bool = True,
    ) -> LLMRuntime:
        """Resolve the immutable runtime selected by one session."""
        name = model_preset_from_metadata(session.metadata)
        if name is None:
            return self._with_session_reasoning_effort(self.llm_runtime(), session)
        try:
            return self._with_session_reasoning_effort(
                self.runtime_resolver.resolve_preset(name),
                session,
            )
        except KeyError:
            if not recover_removed or name in self.runtime_resolver.model_presets:
                raise
            logger.warning(
                "Session '{}' references removed model preset '{}'; falling back to default",
                session.key,
                name,
            )
            session.metadata.pop(SESSION_MODEL_PRESET_METADATA_KEY, None)
            self.sessions.save(session)
            return self._with_session_reasoning_effort(self.llm_runtime(), session)

    def _with_session_reasoning_effort(
        self,
        runtime: LLMRuntime,
        session: Session,
    ) -> LLMRuntime:
        """Apply the session-scoped reasoning effort override on top of a runtime."""
        override = reasoning_effort_from_metadata(session.metadata)
        if override is None or override == runtime.generation.reasoning_effort:
            return runtime
        return runtime.with_generation_overrides(reasoning_effort=override)

    def set_session_model_preset(
        self,
        session_key: str,
        name: str,
    ) -> LLMRuntime:
        """Validate and persist one session's preset selection."""
        runtime = self.runtime_resolver.resolve_preset(name)
        session = self.sessions.get_or_create(session_key)
        session.metadata[SESSION_MODEL_PRESET_METADATA_KEY] = runtime.model_preset
        self.sessions.save(session)
        return runtime

    def _publish_runtime_selection(
        self,
        runtime: LLMRuntime,
        *,
        publish_update: bool = True,
    ) -> None:
        if not publish_update:
            return
        if self._runtime_model_publisher is not None:
            self._runtime_model_publisher(runtime.model, runtime.model_preset)
        self.runtime_event_publisher.runtime_model_changed(
            runtime.model,
            runtime.model_preset,
        )

    def set_model_preset(
        self,
        name: str | None,
        *,
        publish_update: bool = True,
    ) -> LLMRuntime:
        """Select a named default runtime for future turns."""
        old_model = self.model
        runtime = self.runtime_resolver.select_preset(name)
        self._publish_runtime_selection(runtime, publish_update=publish_update)
        logger.info(
            "Runtime model switched for next turn: {} -> {}",
            old_model,
            runtime.model,
        )
        return runtime

    def set_runtime_model(self, model: str) -> LLMRuntime:
        """Select a model on the current provider for future turns."""
        return self.runtime_resolver.select_model(model)

    def set_runtime_context_window(self, context_window_tokens: int) -> LLMRuntime:
        """Select a context limit for future turns."""
        return self.runtime_resolver.select_context_window(context_window_tokens)

    def _register_default_tools(
        self,
        *,
        provider_snapshot_loader: Callable[..., ProviderSnapshot] | None,
    ) -> None:
        """Register the default set of tools via plugin loader."""
        from nanobot.agent.tools.context import ToolContext
        from nanobot.agent.tools.loader import ToolLoader

        ctx = ToolContext(
            config=self.tools_config,
            workspace=str(self.workspace),
            bus=self.bus,
            subagent_manager=self.subagents,
            cron_service=self.cron_service,
            exec_session_manager=self._exec_session_manager,
            sessions=self.sessions,
            provider_snapshot_loader=provider_snapshot_loader,
            image_generation_provider_configs=self._image_generation_provider_configs,
            timezone=self.context.timezone or "UTC",
            workspace_sandbox=self.workspace_scopes.sandbox_status,
            runtime_control=AgentRuntimeControl(self),
            attributes={
                "retrieval_engine": self._retrieval_engine,
                "memory_workspace_ids": self._memory_workspace_ids_for_key,
                # 记忆写入工具（P1）：服务按需解析 + 用户侧总开关门控。
                # 总开关关着时工具根本不注册，与 memory_search 同模式。
                "memory_services": self._memory_services_for_tools,
                "memory_write_enabled": self._memory_write_enabled,
                # 运行时记忆（热记忆）：数据库与作用域都按需解析，注册期不建库。
                "runtime_memory_database": self._runtime_memory_database_for_tools,
                "runtime_memory_scope": self._runtime_memory_scope_for_tools,
                "runtime_memory_write_enabled": self._memory_write_enabled,
                "project_documents_service": self._project_document_service_for_tools,
                "project_documents_enabled": self._memory_write_enabled,
                # 知识工具（RAG）：与 memory_search 同模式注入；值是可调用的惰性
                # provider，注册期不构造服务（服务构造会建库目录、导入 Chroma）。
                "knowledge_service": self._knowledge_service_for_tools,
                "knowledge_workspace_ids": self._memory_workspace_ids_for_key,
                "knowledge_enabled": self._knowledge_tools_enabled,
                "knowledge_graph_enabled": self._knowledge_graph_tools_enabled,
                "knowledge_rewrite_enabled": self._knowledge_rewrite_tools_enabled,
            },
        )
        loader = ToolLoader()
        registered = loader.load(ctx, self.tools)

        logger.info("Registered {} tools: {}", len(registered), registered)

    def register_runtime_context_provider(
        self,
        provider: RuntimeContextProvider,
    ) -> Callable[[], None]:
        """Register a per-turn context provider and return an unsubscribe callback."""
        if provider in self._runtime_context_providers:
            return lambda: None
        self._runtime_context_providers.append(provider)

        def _unsubscribe() -> None:
            with suppress(ValueError):
                self._runtime_context_providers.remove(provider)

        return _unsubscribe

    async def submit_cron_turn(self, msg: InboundMessage) -> OutboundMessage | None:
        return await self._cron_turns.submit(msg)

    async def submit_local_trigger_turn(self, msg: InboundMessage) -> OutboundMessage | None:
        return await self._local_trigger_turns.submit(msg)

    def pending_cron_job_ids_for_session(self, session_key: str) -> set[str]:
        return self._cron_turns.pending_job_ids_for_session(session_key)

    def pending_local_trigger_ids_for_session(self, session_key: str) -> set[str]:
        return self._local_trigger_turns.pending_trigger_ids_for_session(session_key)

    async def _publish_next_deferred_automation_turn(self, session_key: str) -> None:
        await publish_next_deferred_turn(
            deferred_queues=self._deferred_automation_turns,
            publish_inbound=self.bus.publish_inbound,
            session_key=session_key,
        )

    def _persist_user_message_early(
        self,
        msg: InboundMessage,
        session: Session,
        runtime_context_blocks: list[RuntimeContextBlock] | None = None,
        **kwargs: Any,
    ) -> bool:
        """Persist the triggering user message before the turn starts.

        Returns True if the message was persisted.
        """
        if not turn_continuation.should_persist_user_message(msg.metadata):
            return False
        media_paths = [
            path
            for path in (msg.media or [])
            if isinstance(cast(object, path), str) and path
        ]
        content_value = cast(object, msg.content)
        has_text = isinstance(content_value, str) and content_value.strip()
        if has_text or media_paths or runtime_context_blocks:
            extra: dict[str, Any] = ({"media": list(media_paths)} if media_paths else {}) | agent_context.session_extra(msg.metadata)
            extra.update(kwargs)
            text = content_value if isinstance(content_value, str) else ""
            text_override, automation_extra = automation_history_overrides(msg.metadata)
            if text_override is not None:
                text = text_override
            extra.update(automation_extra)
            text, runtime_context_meta = append_runtime_context(
                text,
                runtime_context_blocks or (),
            )
            if runtime_context_meta is not None:
                extra[RUNTIME_CONTEXT_HISTORY_META] = runtime_context_meta
            session.add_message("user", text, **extra)
            self._mark_pending_user_turn(session)
            followup_id = msg.metadata.get(PENDING_FOLLOWUP_ID_KEY)
            if isinstance(followup_id, str) and followup_id:
                acknowledge_pending_followups(session, [followup_id])
            self.sessions.save(session)
            return True
        return False

    def _build_transcript_input(self, ctx: TurnContext) -> TranscriptInput:
        """Capture the persisted history and fresh input as separate transcript parts."""
        assert ctx.session is not None
        return TranscriptInput(
            history=ctx.history,
            current_message=ctx.msg.content,
            media=ctx.msg.media if ctx.kind is TurnKind.USER and ctx.msg.media else None,
            session_summary=ctx.pending_summary,
            runtime_context_blocks=ctx.runtime_context_blocks,
        )

    async def _request_context_for_turn(self, ctx: TurnContext) -> RequestContext:
        assert ctx.session is not None
        scope = self.workspace_scopes.for_turn(
            channel=ctx.delivery.route.channel,
            message_metadata=ctx.msg.metadata,
            session_metadata=ctx.session.metadata,
        )
        attributes = dict(ctx.attributes)
        attributes.pop(PROJECT_DOCUMENT_STATE, None)
        if (
            ctx.kind is TurnKind.USER
            and ctx.original_user_text is not None
            and self._memory_write_enabled()
        ):
            metadata = ctx.session.metadata
            if (
                ctx.delivery.route.channel == self.workspace_scopes.scoped_channel
                and WORKSPACE_SCOPE_METADATA_KEY in ctx.msg.metadata
            ):
                metadata = ctx.msg.metadata
            raw_scope: object = metadata.get(WORKSPACE_SCOPE_METADATA_KEY)
            if isinstance(raw_scope, dict):
                raw_path = cast(dict[str, object], raw_scope).get("project_path")
                if isinstance(raw_path, str):
                    from nanobot.memory.project_document_scopes import registered_project_id

                    workspace_id = await asyncio.to_thread(registered_project_id, raw_path)
                    if workspace_id is not None:
                        attributes[PROJECT_DOCUMENT_STATE] = ProjectDocumentTurnState(workspace_id)
        return RequestContext(
            channel=ctx.delivery.route.channel,
            chat_id=ctx.delivery.route.chat_id,
            message_id=ctx.msg.metadata.get("message_id"),
            session_key=ctx.session_key,
            original_user_text=ctx.original_user_text,
            runtime=ctx.runtime,
            metadata=dict(ctx.msg.metadata or {}),
            attributes=attributes,
            sender_id=ctx.msg.sender_id,
            turn_id=ctx.turn_id,
            workspace=scope.project_path,
        )

    async def _team_context_for_turn(
        self, msg: InboundMessage, session: Session, turn_id: str
    ) -> LeaderTurnContext | None:
        """每回合向注入点取一次团队装配；没注入时恒为 None（普通聊天一行团队代码都不跑）。

        ``turn_id`` 是 loop 的内部轮次 id：可见轮次 id 来自服务端确认的入站 metadata，
        两者都要落到运行记录上（契约 §4），所以注入点必须拿到它，但不能用它替代可见 id。
        """
        provider = self.team_context_provider
        if provider is None:
            return None
        context = provider(msg, session, turn_id)
        if inspect.isawaitable(context):
            return await context
        return context

    def _leader_runtime(self, session: Session, team: LeaderTurnContext) -> LLMRuntime:
        """Leader 档案的 preset 优先；未指定时沿用本会话 runtime（普通聊天的解析路径）。"""
        if team.model_id is None:
            return self.runtime_for_session(session)
        return resolve_leader_runtime(self.runtime_resolver, team)

    def _agent_runtime(self, session: Session, agent: ResolvedAgent) -> LLMRuntime:
        """档案指定的 preset 优先；预设已被删除时回落到会话 runtime，不拦住本轮。"""
        if agent.model_id is None:
            return self.runtime_for_session(session)
        try:
            return self.runtime_resolver.resolve_preset(agent.model_id)
        except (KeyError, ValueError):
            logger.warning(
                "Agent '{}' references unavailable model preset '{}'; "
                "falling back to the session runtime",
                agent.id,
                agent.model_id,
            )
            return self.runtime_for_session(session)

    def _subagent_model_resolver(self, model_id: str) -> "LLMRuntime | None":
        """给 ``SubagentManager`` 用的模型解析器：解析不出来就返回 ``None``。

        这里不能抛异常：子 Agent 跑在后台任务里，异常只会变成一条没人认领的日志，
        而「档案点了模型、实际跑父会话的模型」在结果上完全看不出来。返回 ``None``
        让调用方把这次执行判成失败。
        """
        try:
            return self.runtime_resolver.resolve_preset(model_id)
        except (KeyError, ValueError):
            return None

    def _resolve_turn_agent(
        self,
        msg: InboundMessage,
        session: Session,
        kind: TurnKind,
        tools: ToolRegistry,
    ) -> ResolvedAgent | None:
        """解析本轮接管的 Agent：入站显式指定优先，否则用默认指挥官。

        工具清单取 ``tools`` 里**已在用**的注册表，因此 MCP 与运行时动态工具
        一并参与求交；档案不会凭空造出 loop 没注册的入口。
        """
        if kind is not TurnKind.USER:
            return None
        metadata = msg.metadata if isinstance(msg.metadata, dict) else {}
        raw_agent = metadata.get(AGENT_PROFILE_METADATA_KEY)
        agent_id = (
            raw_agent.strip()
            if isinstance(raw_agent, str) and raw_agent.strip()
            else DEFAULT_MAIN_AGENT_ID
        )
        scope = self.workspace_scopes.for_message(msg, session.metadata)
        try:
            return AgentProfileRuntime(scope.project_path).resolve(
                agent_id,
                workspace=scope.project_path,
                known_tools=tools.tool_names,
            )
        except Exception:
            # 档案目录或技能清单读失败不该让整轮聊天失败；退回框架默认提示词，
            # 与「没指定 Agent」行为一致。
            logger.warning(
                "Agent '{}' could not be resolved for this turn; using default prompt",
                agent_id,
                exc_info=True,
            )
            return None

    def _agent_registry(
        self,
        base: ToolRegistry,
        agent: ResolvedAgent,
    ) -> ToolRegistry:
        """按档案白名单从 ``base`` 造新 registry；白名单为空则主动清空本回合工具。"""
        allowed = agent.tool_names
        if allowed is None or set(base.tool_names) == set(allowed):
            return base
        registry = ToolRegistry()
        for name in base.tool_names:
            if name not in allowed:
                continue
            tool = base.get(name)
            if tool is not None:
                registry.register(tool)
        return registry

    def _team_revision_switched(self, session: Session, team: LeaderTurnContext) -> bool:
        return session.metadata.get(_TEAM_REVISION_METADATA_KEY) != _team_signature(team)

    def _stamp_team_revision(self, session: Session, team: LeaderTurnContext) -> None:
        """记下「这一版团队配置真跑过」（``团队 id @ 修订``）。

        这与 WU-05 持久化的 *选定* 绑定是两件事：选定修订可能在启动前被改，续接失效
        只应以实际执行过的版本为准，否则一次未生效的编辑就会误删 provider 续接。
        签名带上团队 id：换一个团队即使修订号相同，续接也是按别的 Leader 档案装配的。
        """
        session.metadata[_TEAM_REVISION_METADATA_KEY] = _team_signature(team)

    async def _resolve_runtime_context_for_turn(
        self,
        ctx: TurnContext,
    ) -> list[RuntimeContextBlock]:
        assert ctx.request_context is not None
        skill_exclude: set[str] | None = None
        if ctx.team is not None:
            skill_exclude = set(ctx.team.skill_exclude)
        elif ctx.agent is not None:
            skill_exclude = set(ctx.agent.skill_exclude)
        return await self._resolve_runtime_context_for_request(
            ctx.request_context,
            self.tools if ctx.tools is None else ctx.tools,
            skill_exclude=skill_exclude,
        )

    async def _resolve_runtime_context_for_request(
        self,
        request: RequestContext,
        tools: ToolRegistry,
        *,
        skill_exclude: set[str] | None = None,
    ) -> list[RuntimeContextBlock]:
        providers = [
            *tools.get_runtime_context_providers(),
            *self._runtime_context_providers,
        ]
        blocks = runtime_context_blocks_from_metadata(request.metadata)
        blocks.extend(await resolve_runtime_context(providers, request))
        skill_context = self.context.skills.build_explicit_skill_runtime_context(
            request.original_user_text or "",
            exclude=skill_exclude,
        )
        if skill_context is not None and skill_context not in blocks:
            blocks.append(skill_context)
        return blocks

    async def _dispatch_command_inline(
        self,
        msg: InboundMessage,
        key: str,
        raw: str,
        dispatch_fn: Callable[[CommandContext], Awaitable[OutboundMessage | None]],
    ) -> None:
        """Dispatch a command directly from the run() loop and publish the result."""
        if normalize_command_text(raw).lower() == "/compact":
            # Compaction must wait for the active turn to commit its session.
            task = asyncio.create_task(self._dispatch(msg))
            self._track_active_task(key, task)
            # Enter dispatch's cancellation handler before consuming a queued /stop.
            await asyncio.sleep(0)
            return

        async def dispatch_and_publish() -> None:
            ctx = CommandContext(msg=msg, session=None, key=key, raw=raw, loop=self)
            result = await dispatch_fn(ctx)
            if result:
                await self.bus.publish_outbound(result)
            else:
                logger.warning("Command '{}' matched but dispatch returned None", raw)

        # A shell command may run for up to the configured exec timeout. Keep
        # the inbound consumer responsive when it runs beside an active turn.
        if (msg.metadata or {}).get(INBOUND_META_USER_SHELL) is True:
            self.schedule_background(dispatch_and_publish())
            return
        await dispatch_and_publish()

    async def execute_user_shell_command(self, ctx: CommandContext) -> OutboundMessage:
        """Execute one trusted user command with the active workspace policy."""
        metadata = dict(ctx.msg.metadata or {})
        tool = self.tools.get("exec")
        if tool is None:
            content = "Shell execution is disabled in this nanobot configuration."
        else:
            session = ctx.session or self.sessions.get_or_create(ctx.key)
            scope = self.workspace_scopes.for_turn(
                channel=ctx.msg.channel,
                message_metadata=metadata,
                session_metadata=session.metadata,
            )
            request_token = bind_request_context(RequestContext(
                channel=ctx.msg.channel,
                chat_id=ctx.msg.chat_id,
                message_id=metadata.get("message_id"),
                session_key=ctx.key,
                original_user_text=f"!{ctx.args.strip()}",
                runtime=ctx.runtime,
                metadata=metadata,
                sender_id=ctx.msg.sender_id,
                turn_id=metadata.get("webui_turn_id"),
                workspace=scope.project_path,
            ))
            workspace_token = bind_workspace_scope(scope)
            turn_scope_stack = ExitStack()
            try:
                for turn_scope in ctx.turn_scopes:
                    turn_scope_stack.enter_context(turn_scope)
                result = await tool.execute(
                    command=ctx.args.strip(),
                    working_dir=str(scope.project_path),
                )
                content = str(result)
            finally:
                turn_scope_stack.close()
                reset_workspace_scope(workspace_token)
                reset_request_context(request_token)
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content=content,
            metadata={**metadata, "render_as": "text"},
        )

    def _track_active_task(self, key: str, task: asyncio.Task[Any]) -> None:
        """Track active session work until its task group becomes empty."""
        tasks = self._active_tasks.setdefault(key, set())
        tasks.add(task)
        task.add_done_callback(partial(self._active_task_done, key, tasks))

    def _active_task_done(
        self,
        key: str,
        tasks: set[asyncio.Task[Any]],
        task: asyncio.Task[Any],
    ) -> None:
        tasks.discard(task)
        if not tasks and self._active_tasks.get(key) is tasks:
            self._active_tasks.pop(key, None)

    async def _cancel_active_tasks(self, key: str) -> int:
        """Cancel and await all active work for *key*.

        Returns the total number of cancelled tasks, subagents, and exec sessions.
        """
        tasks = tuple(self._active_tasks.pop(key, set()))
        cancelled = sum(1 for t in tasks if not t.done() and t.cancel())
        for t in tasks:
            with suppress(asyncio.CancelledError, Exception):
                await t
        sub_cancelled = await self.subagents.cancel_by_session(key)
        exec_cancelled = await self._exec_session_manager.terminate_by_owner(key)
        team_cancelled = 0
        if self.team_run_cancel_hook is not None:
            # 停聊天就是停团队（契约 §6）：调度器把该会话在场成员的取消 await 完再返回。
            team_cancelled = await self.team_run_cancel_hook(key)
        return cancelled + sub_cancelled + exec_cancelled + team_cancelled

    async def discard_session(self, key: str) -> None:
        """Stop active work for *key* and forget its cached session."""
        self._discarding_sessions.add(key)
        try:
            self.sessions.invalidate(key)
            await self._cancel_active_tasks(key)
        finally:
            self.discard_session_file_state(key)
            self._discarding_sessions.discard(key)

    def discard_session_file_state(self, key: str) -> None:
        """Forget ephemeral file-read state for a reset or removed session."""
        self._file_state_store.discard(key)

    def _effective_session_key(self, msg: InboundMessage) -> str:
        """Return the session key used for task routing and mid-turn injections."""
        if self._unified_session and not msg.session_key_override:
            return UNIFIED_SESSION_KEY
        return msg.session_key

    def _idle_events(
        self,
        session_key: str,
    ) -> EventSink:
        """Bind one idle compaction to its current user-facing destination."""
        session = self.sessions.get_or_create(session_key)
        return self.turn_delivery_factory.session_events(
            session_key, session.metadata,
        )

    def _remember_session_route(
        self,
        session: Session,
        msg: InboundMessage,
        *,
        delivery: TurnDelivery,
        is_user_turn: bool,
    ) -> None:
        """Remember the latest user-facing destination, including channel threads."""
        if (
            not is_user_turn
            or msg.channel in {"cli", "system"}
            or msg.sender_id == "subagent"
        ):
            return
        _, automation_metadata = automation_history_overrides(msg.metadata)
        if automation_metadata:
            return
        delivery.remember_session_route(session.metadata)
        if self._unified_session and session.key == UNIFIED_SESSION_KEY:
            remember_last_channel(session.metadata, msg.channel, msg.chat_id)

    async def _run_agent_loop(
        self,
        transcript_input: TranscriptInput,
        events: EventSink = NO_EVENTS,
        streaming: bool = False,
        *,
        runtime: LLMRuntime,
        session: Session | None = None,
        pending_queue: asyncio.Queue[InboundMessage] | None = None,
        ephemeral: bool = False,
        run_extra_hooks_for_ephemeral: bool = False,
        hooks: list[AgentHook] | None = None,
        hook_factories: list[AgentTurnHookFactory] | None = None,
        turn_scopes: list[AbstractContextManager[Any]] | None = None,
        tools: ToolRegistry | None = None,
        team: LeaderTurnContext | None = None,
        agent: ResolvedAgent | None = None,
        request_context: RequestContext | None = None,
        provider_state: ProviderConversationState | None = None,
        retrieved_memory_section: str = "",
        working_memory_section: str = "",
    ) -> AgentRunResult:
        """Run the agent iteration loop.

        *events*: scoped operation and output events.
        *streaming*: request incremental output from the runner.
        ``resuming=True`` means the active turn continues. ``merge_next=True`` means
        the next text segment belongs to the same user-visible assistant message.

        Returns the complete result produced by ``AgentRunner``.
        """
        self._sync_subagent_runtime_limits()

        # Team Leader 回合的角色段与技能裁剪：三入口（always 段、概览、显式 ``$skill``）
        # 共用同一个排除集，否则概览里藏起来的技能仍能被 ``$name`` 召唤。普通回合
        # 由被 @ 的 Agent（或默认指挥官）提供同一对输入；团队优先。
        if team is not None:
            turn_role_section = team.role_prompt
            turn_skill_exclude = set(team.skill_exclude)
        elif agent is not None:
            turn_role_section = profile_role_section(agent)
            turn_skill_exclude = set(agent.skill_exclude)
        else:
            turn_role_section = None
            turn_skill_exclude = None

        async def _checkpoint(payload: dict[str, Any]) -> None:
            if session is None:
                return
            public_payload = dict(payload)
            private_state = public_payload.pop("provider_state", None)
            public_payload.pop(self._PROVIDER_STATE_CHECKPOINT_VERSION_KEY, None)
            if "provider_state" in payload and (
                private_state is None
                or isinstance(private_state, ProviderConversationState)
            ):
                session.provider_state = private_state
                public_payload[self._PROVIDER_STATE_CHECKPOINT_VERSION_KEY] = (
                    self._PROVIDER_STATE_CHECKPOINT_VERSION
                )
            self._set_runtime_checkpoint(session, public_payload)

        async def _drain_pending(
            *,
            limit: int = _MAX_INJECTIONS_PER_TURN,
            first_msg: InboundMessage | None = None,
        ) -> list[dict[str, Any]]:
            """Drain only messages that are already available."""
            if pending_queue is None:
                return []

            async def _to_user_message(pending_msg: InboundMessage) -> dict[str, Any]:
                content = pending_msg.content
                image_paths = pending_msg.media if pending_msg.media else None
                if image_paths:
                    content, image_paths = reference_non_image_attachments(
                        content,
                        image_paths,
                    )
                    image_paths = image_paths or None
                user_content = self.context.build_user_content(
                    content,
                    image_paths=image_paths,
                )
                row: dict[str, Any] = {"role": "user", "content": user_content}
                metadata_value = cast(object, pending_msg.metadata)
                metadata = (
                    pending_msg.metadata
                    if isinstance(metadata_value, dict)
                    else {}
                )
                if pending_msg.is_user_input:
                    scope = self.workspace_scopes.for_turn(
                        channel=pending_msg.channel,
                        message_metadata=metadata,
                        session_metadata=session.metadata if session is not None else None,
                    )
                    pending_request = RequestContext(
                        channel=pending_msg.channel,
                        chat_id=pending_msg.chat_id,
                        message_id=metadata.get("message_id"),
                        session_key=active_session_key,
                        original_user_text=pending_msg.content,
                        runtime=runtime,
                        metadata=dict(metadata),
                        attributes=dict(request_ctx.attributes),
                        sender_id=pending_msg.sender_id,
                        turn_id=request_ctx.turn_id,
                        workspace=scope.project_path,
                    )
                    blocks = await self._resolve_runtime_context_for_request(
                        pending_request,
                        effective_tools,
                        skill_exclude=turn_skill_exclude,
                    )
                    row["content"], runtime_marker = append_runtime_context(
                        user_content,
                        blocks,
                    )
                    if runtime_marker is not None:
                        row["_meta"] = {
                            RUNTIME_CONTEXT_MESSAGE_META: runtime_marker,
                        }
                if (
                    pending_msg.sender_id == "subagent"
                    and metadata.get("injected_event") == "subagent_result"
                ):
                    subagent_marker: dict[str, Any] = {"kind": "subagent_result"}
                    task_id = metadata.get("subagent_task_id")
                    if isinstance(task_id, str) and task_id:
                        subagent_marker["subagent_task_id"] = task_id
                        row["subagent_task_id"] = task_id
                    row[HIDDEN_HISTORY_META] = subagent_marker
                    row["injected_event"] = "subagent_result"
                followup_id = metadata.get(PENDING_FOLLOWUP_ID_KEY)
                if isinstance(followup_id, str) and followup_id:
                    row[PENDING_FOLLOWUP_ID_KEY] = followup_id
                return row

            items: list[dict[str, Any]] = []
            if first_msg is not None:
                items.append(await _to_user_message(first_msg))
            while len(items) < limit:
                try:
                    items.append(await _to_user_message(pending_queue.get_nowait()))
                except asyncio.QueueEmpty:
                    break

            return items

        terminal_wait_deadline: float | None = None

        async def _wait_for_pending(
            *,
            limit: int = _MAX_INJECTIONS_PER_TURN,
        ) -> list[dict[str, Any]]:
            """Wait for a pending result only when the runner is ready to exit."""
            nonlocal terminal_wait_deadline

            items = await _drain_pending(limit=limit)
            if (
                items
                or pending_queue is None
                or session is None
                or self.subagents.get_running_count_by_session(session.key) == 0
            ):
                return items

            now = asyncio.get_running_loop().time()
            if terminal_wait_deadline is None:
                terminal_wait_deadline = now + _SUBAGENT_TERMINAL_WAIT_SECONDS
            remaining = terminal_wait_deadline - now
            if remaining <= 0:
                return []

            try:
                msg = await asyncio.wait_for(pending_queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                logger.warning(
                    "Timeout waiting for sub-agent completion before session {} exits",
                    session.key,
                )
                return []

            return await _drain_pending(limit=limit, first_msg=msg)

        request_ctx = request_context or RequestContext(
            channel="cli",
            chat_id="direct",
            session_key=session.key if session is not None else None,
            runtime=runtime,
        )
        active_session_key = session.key if session else request_ctx.session_key
        request_metadata = request_ctx.metadata
        effective_scope = self.workspace_scopes.for_turn(
            channel=request_ctx.channel,
            message_metadata=request_metadata,
            session_metadata=session.metadata if session is not None else None,
        )
        transcript_builder = partial(
            self.context.build_transcript,
            channel=request_ctx.channel,
            workspace=effective_scope.project_path,
            include_memory=session.policy.persist if session is not None else True,
            retrieved_memory_section=retrieved_memory_section,
            working_memory_section=working_memory_section,
            role_section=turn_role_section,
            skill_exclude=turn_skill_exclude,
        )
        if request_context is None:
            request_ctx = dataclasses.replace(
                request_ctx,
                workspace=effective_scope.project_path,
            )
        # ``ToolRegistry.__len__`` 让空 registry 变成假值，``or`` 会把「本轮零工具」
        # 静默扩成 loop 的全量集合，因此只按 None 判定「没传」。
        effective_tools = self.tools if tools is None else tools
        file_state_token = bind_file_states(self._file_state_store.for_session(active_session_key))
        request_token = bind_request_context(request_ctx)
        workspace_token = bind_workspace_scope(effective_scope)
        try:
            from nanobot.trajectory import capture as _trajectory_capture

            if retrieved_memory_section:
                _trajectory_capture.context_injected(
                    "retrieved_memory", retrieved_memory_section, source="memory",
                )
            if working_memory_section:
                _trajectory_capture.context_injected(
                    "working_memory", working_memory_section, source="working_memory",
                )
        except Exception:
            logger.exception("trajectory context capture failed")
        turn_scope_stack = ExitStack()
        # Compute lazily because create_goal may create goal metadata during this run.
        def _goal_continue() -> str | None:
            _goal_lines = goal_state_runtime_lines(session.metadata if session is not None else None)
            if not _goal_lines:
                return None
            return (
                "You have an active sustained goal:\n\n"
                + "\n".join(_goal_lines)
                + "\n\nPlease continue working toward the objective using your tools, "
                "or call update_goal with action='complete' if the work is truly finished."
            )

        session_metadata = session.metadata if session is not None else None
        try:
            for scope in turn_scopes or ():
                turn_scope_stack.enter_context(scope)
            hook = build_agent_turn_hook(AgentTurnHookSpec(
                events=events,
                streaming=streaming,
                channel=request_ctx.channel,
                chat_id=request_ctx.chat_id,
                message_id=request_ctx.message_id,
                metadata=request_metadata,
                attributes=dict(request_ctx.attributes),
                session_key=active_session_key,
                workspace=effective_scope.project_path,
                tool_hint_max_length=self.tool_hint_max_length,
                registered_hook_factories=self._hook_factories,
                turn_hook_factories=list(hook_factories or []),
                registered_hooks=self._extra_hooks,
                turn_hooks=list(hooks or []),
                ephemeral=ephemeral,
                run_extra_hooks_for_ephemeral=run_extra_hooks_for_ephemeral,
            ))
            result = await self.runner.run(AgentRunSpec(
                initial_messages=None,
                tools=effective_tools,
                runtime=runtime,
                max_iterations=self.max_iterations,
                max_tool_result_chars=self.max_tool_result_chars,
                transcript_input=transcript_input,
                transcript_builder=transcript_builder,
                hook=hook,
                concurrent_tools=True,
                workspace=effective_scope.project_path,
                session_key=session.key if session else None,
                provider_retry_mode=self.provider_retry_mode,
                checkpoint_callback=_checkpoint,
                consolidate_history=(
                    partial(
                        self.consolidator.summarize_transcript,
                        runtime=runtime,
                        session_key=session.key,
                        tools=effective_tools.get_definitions(),
                    )
                    if session is not None and not ephemeral
                    else None
                ),
                consolidate_provider_compaction=(
                    partial(
                        self.consolidator.summarize_provider_compaction,
                        runtime=runtime,
                        session_key=session.key,
                        tools=effective_tools.get_definitions(),
                    )
                    if session is not None and not ephemeral
                    else None
                ),
                injection_callback=_drain_pending,
                terminal_injection_callback=_wait_for_pending,
                # Sustained goals may legitimately exceed NANOBOT_LLM_TIMEOUT_S; idle stall
                # is still capped by NANOBOT_STREAM_IDLE_TIMEOUT_S in streaming providers.
                llm_timeout_s=runner_wall_llm_timeout_s(
                    self.sessions,
                    session.key if session is not None else request_ctx.session_key,
                    metadata=session_metadata,
                    message_metadata=request_metadata,
                ),
                continuation_callback=_goal_continue,
                finalize_on_max_iterations=turn_continuation.should_finalize_on_max_iterations(
                    pending_queue_available=pending_queue is not None and session is not None,
                    session_metadata=session_metadata,
                    message_metadata=request_metadata,
                ),
                provider_state=provider_state,
                llm_usage_source=source_from_request(
                    active_session_key,
                    channel=request_ctx.channel,
                    metadata=request_metadata,
                ),
                events=events,
            ))
        finally:
            turn_scope_stack.close()
            reset_workspace_scope(workspace_token)
            reset_request_context(request_token)
            reset_file_states(file_state_token)
        if session is not None and not ephemeral:
            session.provider_state = result.provider_state
        if result.stop_reason == "max_iterations":
            logger.warning("Max iterations ({}) reached", self.max_iterations)
            should_stream = turn_continuation.should_stream_budget_response(
                stop_reason=result.stop_reason,
                pending_queue_available=pending_queue is not None and session is not None,
                session_metadata=session_metadata,
                message_metadata=request_metadata,
            )
            # Push final content through stream so streaming channels (e.g. Feishu)
            # update the card instead of leaving it empty.
            if events.publish is not None and streaming and should_stream:
                stream_content = (
                    result.pending_stream_content
                    if result.pending_stream_content is not None
                    else result.final_content or ""
                )
                await events.publish(StreamDeltaEvent(content=stream_content))
                await events.publish(StreamEndEvent())
        elif result.stop_reason == "error":
            logger.error("LLM returned error: {}", (result.final_content or "")[:200])
        return result

    def _check_expired_sessions_if_due(self) -> None:
        """Scan idle sessions no more often than the configured interval."""
        now = time.monotonic()
        if now < self._next_idle_compact_check_at:
            return
        self._next_idle_compact_check_at = now + self._idle_compact_check_interval_s
        self.auto_compact.check_expired(
            self.schedule_background,
            self.runtime_for_session,
            active_session_keys=self._pending_queues.keys(),
        )

    async def run(self) -> None:
        """Run the agent loop, dispatching messages as tasks to stay responsive to /stop."""
        self._running = True
        # 知识入库 worker 跟 loop 同生命周期：不启动就没有 worker，WebUI/CLI 的
        # pending 文档永远不会被处理。停机在 aclose()（本函数 finally 的归宿）。
        await self._start_knowledge_service()
        try:
            logger.info("Agent loop started")

            while self._running:
                try:
                    msg = await asyncio.wait_for(self.bus.consume_inbound(), timeout=1.0)
                except asyncio.TimeoutError:
                    self._check_expired_sessions_if_due()
                    continue
                except asyncio.CancelledError:
                    # Preserve real task cancellation so shutdown can complete cleanly.
                    # Only ignore non-task CancelledError signals that may leak from integrations.
                    if not self._running or task_is_cancelling():
                        raise
                    logger.warning(
                        "Ignoring leaked CancelledError while consuming inbound messages"
                    )
                    continue
                except Exception as e:
                    logger.warning("Error consuming inbound message: {}, continuing...", e)
                    continue

                raw = msg.content.strip()
                effective_key = self._effective_session_key(msg)
                if await agent_context.handle_runtime_control(self, msg, self.tools):
                    continue
                if (
                    msg.require_existing_session
                    and self.sessions.get_cached(effective_key) is None
                ):
                    continue
                if msg.is_user_input:
                    await self.runtime_event_publisher.user_input_accepted(msg, effective_key)
                if msg.channel != "system" and self.commands.is_priority(raw):
                    await self._dispatch_command_inline(
                        msg, effective_key, raw,
                        self.commands.dispatch_priority,
                    )
                    continue
                deferred = False
                for label, coordinator in self._automation_turn_coordinators:
                    if coordinator.defer_if_active(
                        msg,
                        session_key=effective_key,
                        active_session_keys=self._pending_queues.keys(),
                    ):
                        logger.info(
                            "Deferred {} turn for active session {}",
                            label,
                            effective_key,
                        )
                        deferred = True
                        break
                if deferred:
                    continue
                routed_msg = msg
                if effective_key != msg.session_key:
                    routed_msg = dataclasses.replace(
                        msg,
                        session_key_override=effective_key,
                    )
                # A newer WebUI message must supersede an explicit recovery
                # before it is injected into that recovery's pending queue.
                # Without this admission point, a recovered turn could finish
                # first and only then observe the user's newer request.
                if (
                    effective_key in self._pending_queues
                    and msg.channel == "websocket"
                    and self._recovery_admission is not None
                    and not await self._recovery_admission.admit(routed_msg)
                ):
                    continue
                # If this session already has an active pending queue (i.e. a task
                # is processing this session), route the message there for mid-turn
                # injection instead of creating a competing task.
                if effective_key in self._pending_queues:
                    # Non-priority commands must not be queued for injection;
                    # dispatch them directly (same pattern as priority commands).
                    if msg.channel != "system" and self.commands.is_dispatchable_command(raw):
                        await self._dispatch_command_inline(
                            msg, effective_key, raw,
                            self.commands.dispatch,
                        )
                        continue
                    pending_msg = routed_msg
                    session = self.sessions.get_or_create(effective_key)
                    followup_id = record_pending_followup(session, pending_msg)
                    if followup_id is not None:
                        pending_msg = dataclasses.replace(
                            pending_msg,
                            metadata={
                                **pending_msg.metadata,
                                PENDING_FOLLOWUP_ID_KEY: followup_id,
                            },
                        )
                        self.sessions.save(session)
                    try:
                        self._pending_queues[effective_key].put_nowait(pending_msg)
                    except asyncio.QueueFull:
                        logger.warning(
                            "Pending queue full for session {}, falling back to queued task",
                            effective_key,
                        )
                        msg = pending_msg
                    else:
                        logger.info(
                            "Routed follow-up message to pending queue for session {}",
                            effective_key,
                        )
                        continue
                # Compute the effective session key before dispatching
                # This ensures /stop command can find tasks correctly when unified session is enabled
                task = asyncio.create_task(self._dispatch(msg))
                self._track_active_task(effective_key, task)
        finally:
            await self.aclose()

    def preserve_inflight_turns_on_shutdown(self) -> None:
        """Keep durable checkpoints when the owning gateway exits.

        Normal cancellation intentionally materializes partial output so a
        user-stopped turn leaves a readable conversation.  Gateway lifecycle
        shutdown is different: RecoveryCoordinator needs the checkpoint intact
        to safely offer the unfinished turn for explicit continuation later.
        """
        self._preserve_inflight_turns_on_shutdown = True

    async def _dispatch(self, msg: InboundMessage) -> None:
        """Process a message: per-session serial, cross-session concurrent."""
        session_key = self._effective_session_key(msg)
        if session_key != msg.session_key:
            msg = dataclasses.replace(msg, session_key_override=session_key)
        recovery_task_registered = False
        recovery_admission = self._recovery_admission
        current_task: asyncio.Task[Any] | None = None
        if recovery_admission is not None:
            recovery_id = msg.metadata.get(RECOVERY_INBOUND_METADATA_KEY)
            if isinstance(recovery_id, str) and recovery_id:
                current_task = asyncio.current_task()
                if current_task is not None:
                    recovery_admission.register_recovery_task(session_key, current_task)
                    recovery_task_registered = True
            if not await recovery_admission.admit(msg):
                logger.info("Skipped stale recovery for session {}", session_key)
                if recovery_task_registered and current_task is not None:
                    recovery_admission.unregister_recovery_task(session_key, current_task)
                return
        lock = self._get_session_lock(session_key)
        gate = self._concurrency_gate or nullcontext()

        delivery = self.turn_delivery_factory.unrouted(msg, session_key)
        pending: asyncio.Queue[InboundMessage] | None = None
        completion_published = False
        try:
            async with lock, gate:
                # Only the task that owns the session lock may publish the
                # active mid-turn injection queue for this session.
                pending = asyncio.Queue(maxsize=20)
                self._pending_queues[session_key] = pending
                try:
                    delivery = self.turn_delivery_factory.create(
                        msg,
                        session_key,
                        enable_stream=True,
                    )
                    response = await self._process_message(
                        msg,
                        pending_queue=pending,
                        delivery=delivery,
                    )
                    continuing = turn_continuation.internal_continuation_pending(msg.metadata)
                    await delivery.complete(
                        response,
                        publish_completion=not continuing,
                    )
                    completion_published = not continuing
                    for _, coordinator in self._automation_turn_coordinators:
                        coordinator.complete(msg, response=response)
                except asyncio.CancelledError:
                    for _, coordinator in self._automation_turn_coordinators:
                        coordinator.complete(msg, error=asyncio.CancelledError())
                    logger.info("Task cancelled for session {}", session_key)
                    try:
                        await delivery.abort_stream()
                    except Exception:
                        logger.debug(
                            "Could not close stream for cancelled session {}",
                            session_key,
                            exc_info=True,
                        )
                    # An explicit turn stop materializes partial context so
                    # the next prompt can see completed tool results.  Gateway
                    # shutdown keeps the durable checkpoint untouched instead,
                    # allowing RecoveryCoordinator to offer Continue safely.
                    if (
                        session_key in self._discarding_sessions
                        or self._preserve_inflight_turns_on_shutdown
                    ):
                        raise
                    try:
                        key = self._effective_session_key(msg)
                        session = self.sessions.get_or_create(key)
                        if restore_runtime_checkpoint(session):
                            self._clear_pending_user_turn(session)
                            self.sessions.save(session)
                            logger.info(
                                "Restored partial context for cancelled session {}",
                                key,
                            )
                    except Exception:
                        logger.debug(
                            "Could not restore checkpoint for cancelled session {}",
                            session_key,
                            exc_info=True,
                        )
                    raise
                except Exception as exc:
                    logger.exception("Error processing message for session {}", session_key)
                    await delivery.fail(
                        publish_completion=not turn_continuation.internal_continuation_pending(
                            msg.metadata
                        )
                    )
                    for _, coordinator in self._automation_turn_coordinators:
                        coordinator.complete(msg, error=exc)
                finally:
                    # Drain any messages still in the pending queue and re-publish
                    # them to the bus so they are processed as fresh inbound messages
                    # rather than silently lost.  Only remove our own queue; a
                    # later task waiting on the lock must not be able to steal
                    # cleanup ownership.
                    queue = None
                    if self._pending_queues.get(session_key) is pending:
                        queue = self._pending_queues.pop(session_key, None)
                    else:
                        queue = pending
                    if queue is not None:
                        leftover = 0
                        while True:
                            try:
                                item = queue.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                            await self.bus.publish_inbound(item)
                            leftover += 1
                        if leftover:
                            logger.info(
                                "Re-published {} leftover message(s) to bus for session {}",
                                leftover, session_key,
                            )
                    if not turn_continuation.internal_continuation_pending(msg.metadata):
                        await delivery.idle()
                    await self._publish_next_deferred_automation_turn(session_key)
        except asyncio.CancelledError:
            if not completion_published and normalize_command_text(msg.content).lower() == "/compact":
                await delivery.complete(None, publish_completion=True)
            raise
        finally:
            if (
                recovery_task_registered
                and current_task is not None
                and recovery_admission is not None
            ):
                recovery_admission.unregister_recovery_task(session_key, current_task)
            if pending is None:
                await delivery.idle()
                await self._publish_next_deferred_automation_turn(session_key)

    async def aclose(self) -> None:
        """Stop active work, then close resources owned by the agent loop.

        Resource teardown must still run if cancellation interrupts task draining.
        Gateway shutdown deliberately bounds this coroutine, so keeping the cleanup
        phase in ``finally`` prevents a timed-out background task from leaving
        subprocess transports alive after the event loop closes.
        """
        # The loop closes itself from ``run()`` while application shutdown also
        # performs a guaranteed final close. Serialize those owners so they cannot
        # tear down the same resources concurrently.
        close_lock = getattr(self, "_close_lock", None)
        if close_lock is None:
            close_lock = self._close_lock = asyncio.Lock()
        async with close_lock:
            await self._aclose_unlocked()

    async def _aclose_unlocked(self) -> None:
        errors: list[BaseException] = []
        active_task_groups = getattr(self, "_active_tasks", {})
        active_tasks = tuple({task for tasks in active_task_groups.values() for task in tasks})
        active_task_groups.clear()
        current_task = asyncio.current_task()
        active_tasks = tuple(task for task in active_tasks if task is not current_task)
        for task in active_tasks:
            if not task.done():
                task.cancel()
        try:
            if active_tasks:
                await asyncio.gather(*active_tasks, return_exceptions=True)
            if self._background_tasks:
                await asyncio.gather(*self._background_tasks, return_exceptions=True)
        except BaseException as exc:
            errors.append(exc)
        finally:
            self._background_tasks.clear()

        cleanup_steps = (
            self.subagents.close,
            self._close_execution_ledger,
            self._exec_session_manager.close_all,
            self._stop_knowledge_service,
        )
        for cleanup in cleanup_steps:
            try:
                await cleanup()
            except BaseException as exc:
                errors.append(exc)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("failed to close agent resources", errors)

    def schedule_background(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Schedule a coroutine as a tracked background task (drained on shutdown)."""
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def stop(self) -> None:
        """Stop the agent loop."""
        self._running = False
        logger.info("Agent loop stopping")

    async def _process_message(
        self,
        msg: InboundMessage,
        session_key: str | None = None,
        on_progress: Callable[..., Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        pending_queue: asyncio.Queue[InboundMessage] | None = None,
        ephemeral: bool = False,
        run_extra_hooks_for_ephemeral: bool = False,
        hooks: list[AgentHook] | None = None,
        hook_factories: list[AgentTurnHookFactory] | None = None,
        tools: ToolRegistry | None = None,
        runtime: LLMRuntime | None = None,
        delivery: TurnDelivery | None = None,
        on_runtime_admitted: Callable[[LLMRuntime], Awaitable[None]] | None = None,
        attributes: Mapping[str, Any] | None = None,
    ) -> OutboundMessage | None:
        """Process a single inbound message and return the response."""
        kind = TurnKind.USER if msg.is_user_input else TurnKind.SYSTEM
        if kind is TurnKind.SYSTEM:
            destination = (
                msg.chat_id.split(":", 1) if ":" in msg.chat_id else ("cli", msg.chat_id)
            )
            key = session_key or msg.session_key_override or f"{destination[0]}:{destination[1]}"
        else:
            key = session_key or msg.session_key
        if delivery is None:
            delivery = self.turn_delivery_factory.create(msg, key)
        elif delivery.session_key != key:
            raise ValueError("turn delivery session does not match the processing session")
        t0 = time.time()
        ctx = TurnContext(
            msg=msg,
            session=None,
            session_key=key,
            turn_id=f"{key}:{time.time_ns()}",
            runtime=runtime,
            kind=kind,
            delivery=delivery,
            original_user_text=(
                None
                if kind is TurnKind.SYSTEM
                or turn_continuation.internal_continuation_inbound(msg.metadata)
                else msg.content
            ),
            turn_wall_started_at=t0,
            visible_run_started_at=turn_continuation.internal_continuation_run_started_at(
                msg.metadata,
            ),
            events=output_events(
                default=delivery.events,
                on_progress=on_progress,
                on_stream=on_stream,
                on_stream_end=on_stream_end,
            ),
            streaming=on_stream is not None or delivery.streaming,
            on_runtime_admitted=on_runtime_admitted,
            pending_queue=pending_queue,
            ephemeral=ephemeral,
            run_extra_hooks_for_ephemeral=run_extra_hooks_for_ephemeral,
            hooks=list(hooks or []),
            hook_factories=list(hook_factories or []),
            tools=tools,
            attributes=dict(attributes or {}),
        )
        # A streaming callback may be present even when the final text comes from a
        # non-streaming recovery. Only the last completed segment can suppress the
        # regular outbound message.
        if ctx.streaming:
            publish = ctx.events.publish
            segment_streamed_content = False

            async def track_output(event: AgentEvent) -> None:
                nonlocal segment_streamed_content
                if isinstance(event, StreamDeltaEvent) and event.content:
                    segment_streamed_content = True
                elif isinstance(event, StreamEndEvent):
                    ctx.streamed_content = segment_streamed_content
                    segment_streamed_content = False
                if publish is not None:
                    await publish(event)

            ctx.events = EventSink(track_output, ctx.events.accepts)

        try:
            await self._run_turn_stage(ctx, "restore", self._restore_turn)
            await self._run_turn_stage(ctx, "compact", self._compact_session)
            if await self._run_turn_stage(ctx, "command", self._dispatch_command):
                return ctx.outbound
            await self._run_turn_stage(ctx, "build", self._build_turn)
            await self._run_turn_stage(ctx, "run", self._run_turn)
            await self._run_turn_stage(ctx, "save", self._persist_turn)
            await self._run_turn_stage(ctx, "respond", self._prepare_outbound)
        except BaseException:
            # 团队运行不能因为回合半路炸掉就一直挂着「running」。
            await self._finish_team_turn(ctx, delivered=False)
            raise
        if not turn_continuation.internal_continuation_pending(ctx.msg.metadata):
            # 内部续接（跑满轮次预算后排队的下一片）不收口：同一可见轮次还要接着派活。
            await self._finish_team_turn(
                ctx,
                delivered=not ctx.suppress_response and bool((ctx.final_content or "").strip()),
            )
        return ctx.outbound

    async def _finish_team_turn(self, ctx: TurnContext, *, delivered: bool) -> None:
        """回合结束时的团队收口：只有起了运行的回合才有收口动作。"""
        team = ctx.team
        if team is None or team.turn_finalizer is None:
            return
        try:
            await team.turn_finalizer(delivered)
        except Exception:
            # 收口失败不能把已经完成的答案吞掉；运行会由重启恢复路径标成 interrupted。
            logger.exception("team run {} failed to finalize", team.run_id)

    async def _run_turn_stage(
        self,
        ctx: TurnContext,
        name: str,
        handler: Callable[[TurnContext], Awaitable[_T]],
    ) -> _T:
        started_at = time.perf_counter()
        try:
            result = await handler(ctx)
        except Exception:
            duration_ms = (time.perf_counter() - started_at) * 1000
            logger.debug(
                "[turn {}] Stage {} failed after {:.1f}ms",
                ctx.turn_id,
                name,
                duration_ms,
            )
            raise
        duration_ms = (time.perf_counter() - started_at) * 1000
        logger.debug(
            "[turn {}] Stage {} completed in {:.1f}ms",
            ctx.turn_id,
            name,
            duration_ms,
        )
        return result

    def _assemble_outbound(
        self,
        msg: InboundMessage,
        final_content: str,
        stop_reason: str,
        streamed_content: bool,
        *,
        log_content: bool = True,
        turn_latency_ms: int | None = None,
        trace_id: str | None = None,
    ) -> OutboundMessage | None:
        """Assemble the final outbound message from turn results."""
        if log_content:
            preview = final_content[:120] + "..." if len(final_content) > 120 else final_content
            logger.info("Response to {}:{}: {}", msg.channel, msg.sender_id, preview)
        else:
            logger.info("Response to {}:{}: [content hidden]", msg.channel, msg.sender_id)

        event = None
        meta = dict(msg.metadata or {})
        if streamed_content and stop_reason not in {"error", "tool_error"}:
            event = StreamedResponseEvent()
        if turn_latency_ms is not None:
            meta["latency_ms"] = int(turn_latency_ms)
        if trace_id:
            meta["trace_id"] = trace_id

        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=final_content,
            event=event,
            metadata=meta,
        )

    async def _restore_turn(self, ctx: TurnContext) -> None:
        """Restore checkpoint / pending user turn; reference non-image attachments."""
        msg = ctx.msg

        if ctx.kind is TurnKind.USER and msg.media:
            new_content, image_paths = reference_non_image_attachments(
                msg.content,
                msg.media,
            )
            ctx.msg = dataclasses.replace(msg, content=new_content, media=image_paths)
            msg = ctx.msg

        if ctx.session is None:
            if msg.require_existing_session:
                ctx.session = self.sessions.get_cached(ctx.session_key)
                if ctx.session is None:
                    raise RuntimeError("required session is not active")
            else:
                ctx.session = self.sessions.get_or_create(ctx.session_key)
        session = ctx.session
        ctx.ephemeral = ctx.ephemeral or not session.policy.persist
        # ``ToolRegistry.__len__`` 让空集合变成假值：``or`` 会把「本轮零工具」
        # 静默扩成 loop 的全量工具集，只有 None 才代表「没指定，用默认」。
        tools = self.tools if ctx.tools is None else ctx.tools
        if session.policy.disabled_tools:
            restricted = ToolRegistry()
            for name in tools.tool_names:
                tool = tools.get(name)
                if name not in session.policy.disabled_tools and tool:
                    restricted.register(tool)
            tools = restricted
        if ctx.kind is TurnKind.USER and persist_message_binding(session, msg):
            # 绑定先落盘再装配 Leader：会话一旦知道自己是团队会话，重连、重启与后续回合
            # 都读同一份真值，不依赖那条消息还活着。
            self.sessions.save(session)
        ctx.team = await self._team_context_for_turn(msg, session, ctx.turn_id)
        if ctx.team is not None:
            # 白名单与会话禁用取交集：团队不能把会话级禁掉的工具再捞回来。
            tools = build_leader_registry(tools, ctx.team)
        ctx.tools = tools

        if ctx.kind is TurnKind.SYSTEM:
            logger.info("Processing system message from {}", msg.sender_id)
        elif session.policy.log_content:
            preview = msg.content[:80] + "..." if len(msg.content) > 80 else msg.content
            logger.info("Processing message from {}:{}: {}", msg.channel, msg.sender_id, preview)
        else:
            logger.info("Processing message from {}:{}: [content hidden]", msg.channel, msg.sender_id)

        self._remember_session_route(
            session,
            msg,
            delivery=ctx.delivery,
            is_user_turn=ctx.original_user_text is not None,
        )
        await ctx.delivery.started()
        if ctx.kind is TurnKind.USER:
            self.workspace_scopes.persist_message_scope(session, msg)

        if restore_runtime_checkpoint(session):
            self.sessions.save(session)
        if (
            RECOVERY_INBOUND_METADATA_KEY not in msg.metadata
            and restore_pending_interruption(session)
        ):
            self.sessions.save(session)

    async def _compact_session(self, ctx: TurnContext) -> None:
        session = ctx.require_session()
        ctx.session, pending = self.auto_compact.prepare_session(
            session,
            ctx.session_key,
        )
        ctx.pending_summary = pending

    async def _dispatch_command(self, ctx: TurnContext) -> bool:
        if ctx.kind is TurnKind.SYSTEM or ctx.msg.channel == "system":
            return False
        session = ctx.require_session()
        raw = ctx.msg.content.strip()
        _, automation_metadata = automation_history_overrides(ctx.msg.metadata)
        is_user_turn = (
            ctx.original_user_text is not None
            and not automation_metadata
            and ctx.msg.channel != "system"
            and ctx.msg.sender_id != "subagent"
        )
        cmd_ctx = CommandContext(
            msg=ctx.msg,
            session=session,
            key=ctx.session_key,
            raw=raw,
            loop=self,
            runtime=ctx.runtime,
            is_user_turn=is_user_turn,
            turn_scopes=ctx.turn_scopes,
        )
        result = await self.commands.dispatch(cmd_ctx)
        if cmd_ctx.raw.lower() == "/compact":
            # Compaction reports through events, not an archiveable command reply.
            return True
        if result is not None:
            ctx.outbound = result
            # Shortcut commands skip BUILD and SAVE, so we must persist the
            # turn here so WebUI history hydration after _turn_end sees the
            # message.  Mark messages with _command so get_history can filter
            # them out of LLM context.  /new is excluded because it
            # intentionally clears the session.
            if cmd_ctx.raw.lower() != "/new":
                ctx.input_persisted_early = self._persist_user_message_early(
                    ctx.msg, session, _command=True
                )
                session.add_message(
                    "assistant", result.content, _command=True
                )
                self._clear_pending_user_turn(session)
                self.sessions.save(session)
                if not ctx.ephemeral:
                    await self.runtime_event_publisher.session_turn_persisted(
                        ctx.msg,
                        ctx.session_key,
                        turn_id=ctx.turn_id,
                        attributes=ctx.attributes,
                    )
            return True
        return False

    async def _build_turn(self, ctx: TurnContext) -> None:
        # Prompt bookkeeping is per turn and must start before the agent
        # profile renders, since that render is what links a prompt version to
        # this turn's generations.
        try:
            from nanobot.observability.langfuse_prompts import reset_turn_state

            reset_turn_state()
        except Exception:
            logger.exception("Langfuse prompt state reset failed")
        session = ctx.require_session()
        if ctx.team is None and ctx.agent is None:
            base_tools = self.tools if ctx.tools is None else ctx.tools
            ctx.agent = self._resolve_turn_agent(
                ctx.msg,
                session,
                ctx.kind,
                base_tools,
            )
            if ctx.agent is not None:
                ctx.tools = self._agent_registry(base_tools, ctx.agent)
        runtime = ctx.runtime
        if runtime is None:
            if ctx.team is not None:
                runtime = self._leader_runtime(session, ctx.team)
            elif ctx.agent is not None:
                runtime = self._agent_runtime(session, ctx.agent)
            else:
                runtime = self.runtime_for_session(session)
            ctx.runtime = runtime
        if ctx.session_key.startswith("dream:"):
            logger.info(
                "Dream run using model={} (preset={})",
                runtime.model,
                runtime.model_preset or "default",
            )
        if ctx.on_runtime_admitted is not None:
            await ctx.on_runtime_admitted(runtime)
        if not ctx.ephemeral:
            ctx.session, ctx.pending_summary = self.auto_compact.prepare_session(
                session,
                ctx.session_key,
            )
            session = ctx.require_session()
        is_subagent = ctx.kind is TurnKind.SYSTEM and ctx.msg.sender_id == "subagent"

        ctx.history = session.get_history(extend_to_user=is_subagent)
        stored_state = session.provider_state
        if ctx.team is not None and self._team_revision_switched(session, ctx.team):
            # 冻结修订变了：只失效 provider 续接（provider 私有状态按上一版团队装配生成），
            # 用户 transcript 与历史一条都不动。
            session.provider_state = None
            stored_state = None
        if ctx.team is not None:
            self._stamp_team_revision(session, ctx.team)
        subagent_followup_persisted = False
        if is_subagent:
            # Keep the durable internal delivery as an assistant record, but
            # present this completion to the model as fresh follow-up input.
            # Providers without assistant-prefill support drop trailing
            # assistant messages, so using the persisted record as the current
            # prompt would hide an independently dispatched subagent result.
            subagent_followup_persisted = self._persist_subagent_followup(
                session,
                ctx.msg,
            )
            if subagent_followup_persisted:
                logger.debug("Subagent result persisted for session {}", ctx.session_key)
                # Establish a durable, replay-safe baseline before any fallible
                # provider compatibility or prompt assembly work. A compatible
                # staged state replaces this in a second atomic save below.
                session.provider_state = None
                self.sessions.save(session)
            ctx.input_persisted_early = True
        await ctx.delivery.runtime_admitted(runtime)

        ctx.request_context = await self._request_context_for_turn(ctx)
        if PROJECT_DOCUMENT_STATE not in ctx.request_context.attributes and ctx.tools is not None:
            tools = ToolRegistry()
            for name in ctx.tools.tool_names:
                tool = ctx.tools.get(name)
                if name not in PROJECT_DOCUMENT_TOOL_NAMES and tool is not None:
                    tools.register(tool)
            ctx.tools = tools
        if ctx.kind is TurnKind.USER:
            ctx.runtime_context_blocks = await self._resolve_runtime_context_for_turn(ctx)
        staged_provider_state = False
        if stored_state is not None and runtime.provider.can_resume_conversation_state(
            stored_state,
            runtime.model,
        ):
            current_provider_message = self.context.build_current_message(
                ctx.msg.content,
                media=ctx.msg.media if ctx.kind is TurnKind.USER and ctx.msg.media else None,
                runtime_context_blocks=ctx.runtime_context_blocks,
            )
            task_id = ctx.msg.metadata.get("subagent_task_id") if is_subagent else None
            already_staged = False
            if isinstance(task_id, str) and task_id:
                internal_meta = current_provider_message.get("_meta")
                current_provider_message["_meta"] = {
                    **(
                        cast(dict[str, Any], internal_meta)
                        if isinstance(internal_meta, dict)
                        else {}
                    ),
                    _SUBAGENT_PROVIDER_TASK_META: task_id,
                }
                already_staged = any(
                    isinstance(message.get("_meta"), dict)
                    and cast(dict[str, Any], message["_meta"]).get(
                        _SUBAGENT_PROVIDER_TASK_META
                    )
                    == task_id
                    for message in stored_state.pending_messages
                )
            ctx.provider_state = (
                stored_state
                if already_staged
                else stored_state.with_pending_messages([
                    *stored_state.pending_messages,
                    current_provider_message,
                ])
            )
            if (
                not ctx.ephemeral
                and (ctx.kind is TurnKind.USER or subagent_followup_persisted)
            ):
                session.provider_state = ctx.provider_state
                staged_provider_state = True
        elif stored_state is not None:
            session.provider_state = None
        if ctx.kind is TurnKind.USER:
            ctx.input_persisted_early = self._persist_user_message_early(
                ctx.msg,
                session,
                runtime_context_blocks=ctx.runtime_context_blocks,
            )
            if staged_provider_state and not ctx.input_persisted_early:
                session.provider_state = stored_state
        elif subagent_followup_persisted and staged_provider_state:
            # Upgrade the replay-safe baseline to the resumable state before
            # prompt assembly and the first model checkpoint.
            self.sessions.save(session)
        ctx.transcript_input = self._build_transcript_input(ctx)
        # Phase 3 Layer 4 Active Retrieval (T-13): pre-compute the retrieval
        # block here so the sync ``transcript_builder`` partial inside
        # ``_run_agent_loop`` can pick it up via ``build_system_prompt``.
        # Failure-isolated — never breaks BUILD even if retrieval errors out.
        ctx.pending_retrieved_memory_section = await self._compute_retrieval_section(
            query=ctx.msg.content,
            recent_messages=list(ctx.history),
            workspace_ids=self._memory_workspace_ids_for_turn(ctx),
        )
        # Working Memory: 同样在 BUILD 阶段预计算并门控完毕，只把最终字符串
        # 交给同步的 transcript_builder 透传。失败隔离在方法内部。
        ctx.pending_working_memory_section = "\n\n".join(
            part
            for part in (
                self._compute_working_memory_section(
                    ctx.session_key,
                    is_subagent=is_subagent,
                ),
                self._compute_runtime_memory_section(ctx),
            )
            if part
        )

    @staticmethod
    def _memory_workspace_ids_for_path(path: str | None) -> tuple[str, ...]:
        """路径 → 本轮可见的记忆隔离键（全局 + 所属工作区）。"""
        return memory_visibility_ids(memory_workspace_id(path))

    def _memory_workspace_project_path(
        self,
        *,
        channel: str,
        message_metadata: dict[str, Any] | None,
        session_metadata: dict[str, Any] | None,
    ) -> str | None:
        """会话的记忆归属工作区路径 —— 记忆隔离口径的**唯一真相源**。

        - 受管渠道（WebUI）：取该轮生效的工作区作用域。
        - 其它渠道：渠道的默认执行目录**不是**记忆归属，只认会话显式记录的
          ``workspace_scope``；没有显式归属 → ``None``（按 D3 只见全局记忆）。

        写入侧（提取打标）、读取侧（检索可见集合）、面板侧（归属筛选）都必须
        走这一个入口，否则同一会话会出现多套可见集合。
        """
        if channel != self.workspace_scopes.scoped_channel:
            # 其它渠道：只认会话显式记录的归属。
            scope_metadata = (
                cast(dict[str, Any], session_metadata).get("workspace_scope")
                if isinstance(session_metadata, dict)
                else None
            )
            project_path = (
                cast(dict[str, Any], scope_metadata).get("project_path")
                if isinstance(scope_metadata, dict)
                else None
            )
            return project_path if isinstance(project_path, str) and project_path else None
        # 受管渠道：没有**显式**作用域时不得把默认执行目录当成归属——
        # 那会让「没选项目」的会话拥有一套与写入侧不同的可见集合（D3）。
        if not _has_explicit_workspace_scope(message_metadata, session_metadata):
            return None
        scope = self.workspace_scopes.for_turn(
            channel=channel,
            message_metadata=message_metadata,
            session_metadata=session_metadata,
        )
        return str(scope.project_path)

    def _memory_workspace_scope_for_context(
        self, context: AgentTurnHookContext
    ) -> dict[str, str] | None:
        """提取 hook 的归属工作区（记忆隔离口径）。

        idle / 增量提取会**重建** Session；不把归属带过去，落库就会退化成全局
        记忆（``workspace_id='default'``）→ 其他工作区也能召回本工作区的记忆。
        这里与读取侧共用 ``_memory_workspace_project_path``，保证同一会话只有
        一套可见集合。
        """
        session_metadata: dict[str, Any] | None = None
        if context.session_key:
            cached = self.sessions.get_cached(context.session_key)
            if cached is not None:
                session_metadata = cached.metadata
        project_path = self._memory_workspace_project_path(
            channel=context.channel,
            message_metadata=context.metadata,
            session_metadata=session_metadata,
        )
        if not project_path:
            return None
        return {"project_path": project_path}

    def _memory_workspace_ids_for_turn(self, ctx: TurnContext) -> tuple[str, ...]:
        """按本轮工作区作用域计算可见集合，渠道无归属时只读全局。"""
        project_path = self._memory_workspace_project_path(
            channel=ctx.msg.channel,
            message_metadata=ctx.msg.metadata,
            session_metadata=ctx.session.metadata if ctx.session is not None else None,
        )
        return self._memory_workspace_ids_for_path(project_path)

    def _memory_workspace_ids_for_key(self, session_key: str) -> tuple[str, ...]:
        """工具侧只读会话内存缓存解析归属，未命中时退化为全局集合。"""
        session = self.sessions.get_cached(session_key)
        if session is None:
            return self._memory_workspace_ids_for_path(None)
        scope = session.metadata.get("workspace_scope")
        project_path = (
            cast(dict[str, Any], scope).get("project_path") if isinstance(scope, dict) else None
        )
        return self._memory_workspace_ids_for_path(
            project_path if isinstance(project_path, str) else None
        )

    async def _compute_retrieval_section(
        self,
        *,
        query: str,
        recent_messages: list[dict[str, Any]],
        workspace_ids: Sequence[str] | None = None,
    ) -> str:
        """Compute the Layer 4 retrieval markdown block (T-13).

        Returns ``""`` when the feature is disabled, when the engine is not
        wired, when the preprocessor gate short-circuits, or when retrieval
        raises. Never propagates exceptions to the caller — failures must not
        block the BUILD stage.
        """
        try:
            section, _injected_ids = await self.context._build_memory_section_with_ids(
                query=query,
                recent_messages=recent_messages,
                workspace_ids=workspace_ids,
            )
            return section
        except Exception as exc:  # noqa: BLE001 - 记忆注入失败不该打断对话
            logger.warning(
                "Active retrieval failed during _build_turn; "
                "system prompt will omit the Layer 4 block: {}: {!r}",
                type(exc).__name__,
                exc,
            )
            return ""

    async def _run_turn(self, ctx: TurnContext) -> None:
        runtime = ctx.require_runtime()
        if ctx.visible_run_started_at is None:
            ctx.visible_run_started_at = time.time()
        await ctx.delivery.running(started_at=ctx.visible_run_started_at)
        assert ctx.transcript_input is not None
        from nanobot.trajectory.context import bind_trace_recorder, reset_trace_recorder

        trace_recorder = self._start_turn_trace(ctx)
        trace_token = bind_trace_recorder(trace_recorder) if trace_recorder is not None else None
        from nanobot.observability.langfuse_tracing import (
            finish_turn_trace,
            register_turn_trace,
            start_turn_trace,
        )

        langfuse_trace = start_turn_trace(
            session_key=ctx.session_key,
            channel=ctx.delivery.route.channel,
            sender_id=(
                ctx.request_context.sender_id if ctx.request_context is not None else "unknown"
            ),
            turn_id=ctx.turn_id,
            user_input=ctx.original_user_text,
        )
        ctx.langfuse_trace_id = langfuse_trace.trace_id
        register_turn_trace(ctx.turn_id, langfuse_trace.trace_id)
        from nanobot.webui.metadata import WEBUI_TURN_METADATA_KEY

        webui_turn_id = (
            ctx.msg.metadata.get(WEBUI_TURN_METADATA_KEY) if ctx.msg is not None else None
        )
        if isinstance(webui_turn_id, str):
            register_turn_trace(webui_turn_id, langfuse_trace.trace_id)
        trace_status = "succeeded"
        trace_stop_reason: str | None = None
        try:
            with capture_message_deliveries() as message_sends:
                result = await self._run_agent_loop(
                    ctx.transcript_input,
                    runtime=runtime,
                    streaming=ctx.streaming,
                    session=ctx.session,
                    pending_queue=ctx.pending_queue,
                    ephemeral=ctx.ephemeral,
                    run_extra_hooks_for_ephemeral=ctx.run_extra_hooks_for_ephemeral,
                    hooks=ctx.hooks,
                    hook_factories=ctx.hook_factories,
                    turn_scopes=ctx.turn_scopes,
                    tools=ctx.tools,
                    team=ctx.team,
                    agent=ctx.agent,
                    request_context=ctx.request_context,
                    provider_state=ctx.provider_state,
                    retrieved_memory_section=ctx.pending_retrieved_memory_section,
                    working_memory_section=ctx.pending_working_memory_section,
                    events=ctx.events,
                )
            ctx.final_content = result.final_content
            ctx.all_messages = result.messages
            ctx.summary_checkpoint = result.summary_checkpoint
            ctx.provider_compaction_applied = result.provider_compaction_applied
            ctx.stop_reason = result.stop_reason
            ctx.failure_error_kind = result.failure_error_kind
            trace_stop_reason = result.stop_reason
            if result.error is not None or result.stop_reason in {"error", "cancelled"}:
                trace_status = "failed"
            if (
                ctx.kind is TurnKind.USER
                and (ctx.delivery.route.channel, ctx.delivery.route.chat_id) in message_sends
                and (not result.had_injections or result.stop_reason == "empty_final_response")
            ):
                ctx.suppress_response = True
            ctx.usage = result.usage
            ctx.delivery.record_usage(result.round_usages)
        except asyncio.CancelledError:
            trace_status = "cancelled"
            raise
        except BaseException:
            trace_status = "failed"
            raise
        finally:
            if trace_recorder is not None:
                try:
                    trace_recorder.finish(status=trace_status, stop_reason=trace_stop_reason)
                except Exception:
                    logger.exception("trajectory run finish failed")
            if trace_token is not None:
                reset_trace_recorder(trace_token)
            finish_turn_trace(
                langfuse_trace,
                output=ctx.final_content,
                status=trace_status,
                error=ctx.failure_error_kind,
            )
            from nanobot.observability.langfuse_tracing import remember_turn_content

            remember_turn_content(
                langfuse_trace.trace_id,
                ctx.original_user_text or "",
                ctx.final_content or "",
            )
        if ctx.kind is TurnKind.USER:
            await turn_continuation.maybe_continue_turn(ctx)

    def _start_turn_trace(self, ctx: TurnContext) -> Any:
        """Create and bind this turn's trace recorder (fail-open)."""
        try:
            from nanobot.trajectory import trajectory_service

            service = trajectory_service()
            if service.mode == "off":
                return None
            request_ctx = ctx.request_context
            metadata = request_ctx.metadata if request_ctx is not None else {}
            channel = request_ctx.channel if request_ctx is not None else "cli"
            scope = self.workspace_scopes.for_turn(
                channel=channel,
                message_metadata=metadata,
                session_metadata=ctx.session.metadata if ctx.session is not None else None,
            )
            source = self._trajectory_source(channel, ctx.kind, metadata)
            recorder = service.begin_run(
                workspace=str(scope.project_path),
                session_id=ctx.session_key,
                turn_id=ctx.turn_id or None,
                source=source,
                ephemeral=ctx.ephemeral,
                purpose="chat" if ctx.kind is TurnKind.USER else "system",
                visible=False,
                agent_id=getattr(ctx.agent, "id", None) if ctx.agent is not None else None,
                agent_name=getattr(ctx.agent, "name", None) if ctx.agent is not None else None,
            )
            if recorder is None:
                return None
            content: object = (
                ctx.original_user_text
                if ctx.original_user_text is not None
                else ctx.msg.content
            )
            if isinstance(content, list):
                content = {"blocks": content}
            recorder.input_recorded(content, source=source)
            return recorder
        except Exception:
            logger.exception("trajectory turn start failed")
            return None

    @staticmethod
    def _trajectory_source(channel: str, kind: TurnKind, metadata: Any) -> str:
        if channel in {"cron", "local_trigger"}:
            return "cron"
        if channel in {"dream", "memory"}:
            return "dream"
        if channel in {"api", "openai", "http"}:
            return "api"
        if kind is TurnKind.SYSTEM:
            return "system"
        declared = metadata.get("source") if hasattr(metadata, "get") else None
        return declared if declared in {"user", "api", "cron", "dream", "system"} else "user"

    async def _persist_turn(self, ctx: TurnContext) -> None:
        session = ctx.require_session()
        turn_continuation.prepare_save_boundary(ctx)

        if (
            ctx.kind is TurnKind.USER
            and (ctx.final_content is None or not ctx.final_content.strip())
            and not ctx.suppress_response
        ):
            ctx.final_content = EMPTY_FINAL_RESPONSE_MESSAGE

        latency_started_at = (
            ctx.visible_run_started_at
            if (
                ctx.kind is TurnKind.SYSTEM
                or turn_continuation.internal_continuation_inbound(ctx.msg.metadata)
            )
            and ctx.visible_run_started_at is not None
            else ctx.turn_wall_started_at
        )
        ctx.turn_latency_ms = max(0, int((time.time() - latency_started_at) * 1000))
        if ctx.usage is not None and not ctx.ephemeral:
            session.metadata["_last_usage"] = ctx.usage.to_dict()
        self._save_turn(
            session, ctx.all_messages, ctx.save_skip,
            turn_latency_ms=ctx.turn_latency_ms,
            summary_checkpoint=ctx.summary_checkpoint,
            input_persisted_early=ctx.input_persisted_early,
        )
        if (
            not ctx.ephemeral
            and ctx.provider_compaction_applied
            and ctx.summary_checkpoint is not None
        ):
            # The next request must rebuild from the portable checkpoint;
            # the opaque continuation predates that transcript rewrite.
            session.provider_state = None
        ctx.delivery.record_latency(ctx.turn_latency_ms)
        self._clear_pending_user_turn(session)
        self._clear_runtime_checkpoint(session)
        self.sessions.save(session)
        if not ctx.ephemeral:
            await self.runtime_event_publisher.session_turn_persisted(
                ctx.msg,
                ctx.session_key,
                turn_id=ctx.turn_id,
                attributes=ctx.attributes,
            )

    async def _prepare_outbound(self, ctx: TurnContext) -> None:
        ctx.delivery.record_stop_reason(
            ctx.stop_reason,
            failure_error_kind=ctx.failure_error_kind,
        )
        if ctx.suppress_response:
            ctx.outbound = None
            return
        if ctx.kind is TurnKind.SYSTEM:
            ctx.outbound = ctx.delivery.background_response(
                ctx.final_content,
                stop_reason=ctx.stop_reason,
                streamed=ctx.streamed_content,
                latency_ms=ctx.turn_latency_ms,
            )
            return
        ctx.outbound = self._assemble_outbound(
            ctx.delivery.delivery_message,
            cast(str, ctx.final_content),
            ctx.stop_reason,
            ctx.streamed_content,
            log_content=ctx.require_session().policy.log_content,
            turn_latency_ms=ctx.turn_latency_ms,
            trace_id=ctx.langfuse_trace_id,
        )
        if ctx.ephemeral and ctx.outbound is not None:
            ctx.outbound.metadata["_stop_reason"] = ctx.stop_reason

    def _sanitize_persisted_blocks(
        self,
        content: list[object],
        *,
        should_truncate_text: bool = False,
    ) -> list[object]:
        """Strip volatile multimodal payloads before writing session history."""
        filtered: list[object] = []
        for block in content:
            if not isinstance(block, dict):
                filtered.append(block)
                continue

            block_data = cast(dict[str, Any], block)
            image_url = cast(dict[str, Any], block_data.get("image_url", {}))
            if block_data.get("type") == "image_url" and str(
                image_url.get("url", "")
            ).startswith("data:image/"):
                internal_meta = cast(dict[str, Any], block_data.get("_meta") or {})
                path = cast(str, internal_meta.get("path", ""))
                filtered.append(
                    {"type": "text", "text": image_placeholder_text(path)}
                )
                continue

            if block_data.get("type") == "text" and isinstance(
                block_data.get("text"),
                str,
            ):
                text = cast(str, block_data["text"])
                if should_truncate_text and len(text) > self.max_tool_result_chars:
                    text = truncate_text_fn(text, self.max_tool_result_chars)
                filtered.append({**block_data, "text": text})
                continue

            filtered.append(block_data)

        return filtered

    @staticmethod
    def _insert_summary_checkpoint(
        session: Session,
        checkpoint: SessionSummaryCheckpoint,
        *,
        insert_at: int | None = None,
    ) -> None:
        """Commit a replacement summary and its hidden transcript boundary."""
        hint = {
            "role": "user",
            "content": SUMMARY_CONTINUATION_TEXT,
            HIDDEN_HISTORY_META: True,
            "timestamp": datetime.now().isoformat(),
        }
        if insert_at is None:
            session.messages.append(hint)
            checkpoint_session_index = len(session.messages) - 1
        else:
            session.messages.insert(insert_at, hint)
            checkpoint_session_index = insert_at
        session.metadata["_last_summary"] = {
            "text": checkpoint.summary,
            "last_active": session.updated_at.isoformat(),
        }
        session.last_archived = checkpoint_session_index

    @staticmethod
    def _validated_checkpoint_boundary(
        checkpoint: SessionSummaryCheckpoint | None,
        *,
        skip: int,
        message_count: int,
        session_key: str,
    ) -> int | None:
        """Return a checkpoint boundary only when it belongs to this turn."""
        if checkpoint is None:
            return None
        boundary = checkpoint.transcript_boundary
        if skip - 1 <= boundary <= message_count:
            return boundary
        logger.warning(
            "Ignoring invalid summary boundary {} outside [{}, {}] for {}",
            boundary,
            skip - 1,
            message_count,
            session_key,
        )
        return None

    def _save_turn(
        self,
        session: Session,
        messages: list[dict[str, Any]],
        skip: int,
        *,
        turn_latency_ms: int | None = None,
        summary_checkpoint: SessionSummaryCheckpoint | None = None,
        input_persisted_early: bool = False,
    ) -> None:
        """Commit new-turn messages and an optional summary boundary."""
        declared_tool_call_ids = {
            str(tc["id"])
            for m in session.messages
            if m.get("role") == "assistant"
            for tc_value in cast(Iterable[object], m.get("tool_calls") or [])
            if isinstance(tc_value, dict)
            for tc in (cast(dict[str, Any], tc_value),)
            if tc.get("id")
        }
        fulfilled_tool_call_ids = {
            str(m["tool_call_id"])
            for m in session.messages
            if m.get("role") == "tool" and m.get("tool_call_id")
        }
        last_assistant_idx: int | None = None
        saved_followup_ids: set[str] = set()
        checkpoint_boundary = self._validated_checkpoint_boundary(
            summary_checkpoint,
            skip=skip,
            message_count=len(messages),
            session_key=session.key,
        )

        # The trigger input may already be the session tail while still being
        # the first message after the replacement checkpoint.
        if summary_checkpoint is not None and checkpoint_boundary == skip - 1:
            insert_at = len(session.messages) - (1 if input_persisted_early else 0)
            self._insert_summary_checkpoint(
                session,
                summary_checkpoint,
                insert_at=insert_at,
            )

        for message_index, message in enumerate(messages[skip:], start=skip):
            # Insert against the raw transcript index before filtering the
            # message so persistence cleanup cannot shift the H/Δ boundary.
            if summary_checkpoint is not None and checkpoint_boundary == message_index:
                self._insert_summary_checkpoint(session, summary_checkpoint)

            entry = dict(message)
            followup_id_value = cast(object, entry.pop(PENDING_FOLLOWUP_ID_KEY, None))
            followup_ids = (
                [followup_id_value]
                if isinstance(followup_id_value, str)
                else [
                    followup_id
                    for followup_id in cast(list[object], followup_id_value)
                    if isinstance(followup_id, str)
                ]
                if isinstance(followup_id_value, list)
                else []
            )
            internal_meta = cast(object, entry.pop("_meta", None))
            runtime_context_meta = (
                cast(dict[str, Any], internal_meta).get(
                    RUNTIME_CONTEXT_MESSAGE_META
                )
                if isinstance(internal_meta, dict)
                else None
            )
            role, content = entry.get("role"), entry.get("content")
            if role == "assistant" and not content and not entry.get("tool_calls"):
                continue  # skip empty assistant messages — they poison session context
            if role == "tool":
                tool_call_id = entry.get("tool_call_id")
                tool_call_id_str = str(tool_call_id) if tool_call_id else ""
                if (
                    not tool_call_id_str
                    or tool_call_id_str not in declared_tool_call_ids
                    or tool_call_id_str in fulfilled_tool_call_ids
                ):
                    # Undeclared tool results corrupt future provider requests.
                    logger.warning(
                        "Dropping invalid tool result {} from session {} during persistence",
                        tool_call_id_str or "(missing id)",
                        session.key,
                    )
                    continue
                fulfilled_tool_call_ids.add(tool_call_id_str)
                if isinstance(content, str) and len(content) > self.max_tool_result_chars:
                    entry["content"] = truncate_text_fn(content, self.max_tool_result_chars)
                elif isinstance(content, list):
                    filtered = self._sanitize_persisted_blocks(
                        cast(list[object], content),
                        should_truncate_text=True,
                    )
                    if not filtered:
                        # Preserve the tool_call/result pair after block filtering.
                        filtered = [
                            {"type": "text", "text": "[tool result omitted during persistence]"}
                        ]
                    entry["content"] = filtered
            elif role == "user":
                if isinstance(content, list):
                    filtered = self._sanitize_persisted_blocks(
                        cast(list[object], content),
                    )
                    if not filtered:
                        continue
                    entry["content"] = filtered
                if isinstance(runtime_context_meta, dict):
                    entry[RUNTIME_CONTEXT_HISTORY_META] = runtime_context_meta
            entry.setdefault("timestamp", datetime.now().isoformat())
            session.messages.append(entry)
            if role == "user":
                saved_followup_ids.update(followup_id for followup_id in followup_ids if followup_id)
            if role == "assistant":
                last_assistant_idx = len(session.messages) - 1
                declared_tool_call_ids.update(
                    str(tc["id"])
                    for tc_value in cast(
                        Iterable[object],
                        entry.get("tool_calls") or [],
                    )
                    if isinstance(tc_value, dict)
                    for tc in (cast(dict[str, Any], tc_value),)
                    if tc.get("id")
                )
        if summary_checkpoint is not None and checkpoint_boundary == len(messages):
            self._insert_summary_checkpoint(session, summary_checkpoint)
        if turn_latency_ms is not None and last_assistant_idx is not None:
            session.messages[last_assistant_idx]["latency_ms"] = int(turn_latency_ms)
        if saved_followup_ids:
            acknowledge_pending_followups(session, saved_followup_ids)
        session.updated_at = datetime.now()

    def _persist_subagent_followup(self, session: Session, msg: InboundMessage) -> bool:
        """Persist subagent follow-ups before prompt assembly so history stays durable.

        Returns True if a new entry was appended; False if the follow-up was
        deduped (same ``subagent_task_id`` already in session) or carries no
        content worth persisting.
        """
        if not msg.content:
            return False
        metadata_value = cast(object, msg.metadata)
        task_id = (
            msg.metadata.get("subagent_task_id")
            if isinstance(metadata_value, dict)
            else None
        )
        if task_id and any(
            m.get("injected_event") == "subagent_result" and m.get("subagent_task_id") == task_id
            for m in session.messages
        ):
            return False
        session.add_message(
            "assistant",
            msg.content,
            sender_id=msg.sender_id,
            injected_event="subagent_result",
            subagent_task_id=task_id,
        )
        return True

    def _set_runtime_checkpoint(self, session: Session, payload: dict[str, Any]) -> None:
        """Persist the latest in-flight turn state into session metadata."""
        session.metadata[self._RUNTIME_CHECKPOINT_KEY] = payload
        self.sessions.save_runtime_checkpoint(session)

    def _mark_pending_user_turn(self, session: Session) -> None:
        session.metadata[self._PENDING_USER_TURN_KEY] = True

    def _clear_pending_user_turn(self, session: Session) -> None:
        session.metadata.pop(self._PENDING_USER_TURN_KEY, None)

    def _clear_runtime_checkpoint(self, session: Session) -> None:
        if self._RUNTIME_CHECKPOINT_KEY in session.metadata:
            session.metadata.pop(self._RUNTIME_CHECKPOINT_KEY, None)

    async def process_direct(
        self,
        content: str,
        session_key: str = "cli:direct",
        channel: str = "cli",
        chat_id: str = "direct",
        sender_id: str = "user",
        media: list[str] | None = None,
        on_progress: Callable[..., Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        ephemeral: bool = False,
        _run_extra_hooks_for_ephemeral: bool = False,
        hooks: list[AgentHook] | None = None,
        hook_factories: list[AgentTurnHookFactory] | None = None,
        tools: ToolRegistry | None = None,
        persist_user_message: bool = True,
        runtime: LLMRuntime | None = None,
        on_runtime_admitted: Callable[[LLMRuntime], Awaitable[None]] | None = None,
        attributes: Mapping[str, Any] | None = None,
        extra_metadata: Mapping[str, Any] | None = None,
    ) -> OutboundMessage | None:
        """Process an external message directly and return the outbound payload."""
        if channel == "system":
            raise ValueError("channel 'system' is reserved for internal messages")
        metadata: dict[str, Any] = {}
        if not persist_user_message:
            metadata[turn_continuation.SKIP_USER_PERSIST_META] = True
        if extra_metadata:
            # 评估等受信调用方按需注入受信 metadata（如 agent_id 接管本轮档案）。
            metadata.update(dict(extra_metadata))
        msg = InboundMessage(
            channel=channel, sender_id=sender_id, chat_id=chat_id,
            content=content, media=media or [], metadata=metadata,
        )
        # Share the dispatch lock so direct calls serialize with bus turns.
        lock = self._get_session_lock(session_key)
        try:
            async with lock:
                kwargs: dict[str, Any] = {
                    "session_key": session_key,
                    "on_progress": on_progress,
                    "on_stream": on_stream,
                    "on_stream_end": on_stream_end,
                    "ephemeral": ephemeral,
                }
                if _run_extra_hooks_for_ephemeral:
                    kwargs["run_extra_hooks_for_ephemeral"] = True
                if hooks is not None:
                    kwargs["hooks"] = hooks
                if hook_factories is not None:
                    kwargs["hook_factories"] = hook_factories
                if tools is not None:
                    kwargs["tools"] = tools
                if runtime is not None:
                    kwargs["runtime"] = runtime
                if on_runtime_admitted is not None:
                    kwargs["on_runtime_admitted"] = on_runtime_admitted
                if attributes is not None:
                    kwargs["attributes"] = dict(attributes)
                return await self._process_message(
                    msg,
                    **kwargs,
                )
        finally:
            await self.runtime_event_publisher.run_status_changed(msg, session_key, "idle")
            self.runtime_event_publisher.clear_turn(session_key)

    def _get_session_lock(self, session_key: str) -> asyncio.Lock:
        """Return the shared lock while allowing idle session entries to expire."""
        lock = self._session_locks.get(session_key)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_key] = lock
        return lock
