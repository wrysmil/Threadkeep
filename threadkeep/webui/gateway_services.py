"""Composition helpers for the embedded WebUI gateway."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, cast

from loguru import logger as default_logger

from threadkeep.config.loader import get_config_path
from threadkeep.config.loader import load_config as _load_config
from threadkeep.memory.lifecycle import MemoryLifecycle
from threadkeep.memory.project_document_scopes import registered_project_scopes
from threadkeep.memory.project_documents import ProjectDocumentService
from threadkeep.teams.binding import SESSION_TEAM_BINDING_KEY, TeamBindingStore
from threadkeep.teams.runs import TeamRunController
from threadkeep.teams.service import TeamService
from threadkeep.teams.turn import TeamLeaderTurns, build_team_turns, resolve_session_runtime
from threadkeep.webui import (
    agents_api,
    identity_api,
    memory_api,
    project_documents_api,
    teams_api,
    writing_api,
    writing_collab_api,
)
from threadkeep.webui.agents_routes import AgentSettingsOperations
from threadkeep.webui.gateway_endpoint import WebUIGatewayEndpoint
from threadkeep.webui.gateway_tokens import GatewayTokenStore
from threadkeep.webui.identity_routes import IdentitySettingsOperations
from threadkeep.webui.ingress_policy import DEFAULT_WEBUI_INGRESS_POLICY, WebUIIngressPolicy
from threadkeep.webui.media_gateway import WebUIMediaGateway
from threadkeep.webui.memory_routes import MemorySettingsOperations
from threadkeep.webui.memory_services import MemoryServices
from threadkeep.webui.session_identity import webui_session_key
from threadkeep.webui.session_projection import WebUISessionProjection
from threadkeep.webui.settings_contracts import WebUISettingsError
from threadkeep.webui.settings_services import WebUISettingsServices
from threadkeep.webui.subagent_execution_routes import (
    SubagentExecutionSettingsOperations,
    build_subagent_execution_operations,
)
from threadkeep.webui.teams_routes import TeamSettingsOperations
from threadkeep.webui.temporary_chats import WebUITemporaryChats
from threadkeep.webui.transcript import WebUITranscriptRecorder
from threadkeep.webui.workspaces import WebUIWorkspaceController
from threadkeep.webui.writing_collab_api import WritingCollabServices
from threadkeep.webui.writing_collab_routes import WritingCollabSettingsOperations
from threadkeep.webui.writing_routes import WritingSettingsOperations
from threadkeep.webui.writing_services import WritingServices
from threadkeep.webui.ws_http import GatewayHTTPHandler
from threadkeep.writing.database import WritingDatabase
from threadkeep.writing.run_extension import WritingRunExtension, publish_writing_changed
from threadkeep.writing.session_binding import SessionStoreLike, WritingSessionBinder
from threadkeep.writing.team_seed import writing_team_seed_request_id, writing_team_template

if TYPE_CHECKING:
    from threadkeep.bus.queue import MessageBus
    from threadkeep.channels.websocket.runtime import WebSocketConfig
    from threadkeep.config.schema import Config
    from threadkeep.cron.service import CronService
    from threadkeep.session.manager import SessionManager
    from threadkeep.subagent_executions import ExecutionRepository
    from threadkeep.triggers.local_store import LocalTriggerStore
    from threadkeep.webui.knowledge_api import KnowledgeApi


_TRAJECTORY_WS_CONTEXT: dict[str, Any] = {}
_TRAJECTORY_WS_INSTALLED = False


def _install_trajectory_ws(bus: "MessageBus") -> None:
    """Publish committed trajectory batches as WebSocket frames (installed once)."""
    global _TRAJECTORY_WS_INSTALLED
    try:
        loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    _TRAJECTORY_WS_CONTEXT["bus"] = bus
    _TRAJECTORY_WS_CONTEXT["loop"] = loop
    if _TRAJECTORY_WS_INSTALLED:
        return
    from threadkeep.trajectory import trajectory_service
    from threadkeep.webui.outbound_wire import TrajectoryBatchWireEvent

    def _publish(batch: Any) -> None:
        context = _TRAJECTORY_WS_CONTEXT
        bus_ref = context.get("bus")
        loop_ref = context.get("loop")
        if bus_ref is None or loop_ref is None or loop_ref.is_closed():
            return
        session_id = str(getattr(batch, "session_id", ""))
        if not session_id.startswith("websocket:"):
            return
        chat_id = session_id.split(":", 1)[1]
        data = {
            "sessionId": session_id,
            "fromSeq": batch.from_seq,
            "toSeq": batch.to_seq,
            "durableSeq": batch.durable_seq,
            "historyGeneration": batch.history_generation,
            "events": [event.to_dict() for event in batch.events],
            "recordUpdates": [record.to_dict() for record in batch.record_updates],
        }
        try:
            asyncio.run_coroutine_threadsafe(
                bus_ref.publish_event(
                    TrajectoryBatchWireEvent(data=data),
                    channel="websocket",
                    chat_id=chat_id,
                ),
                loop_ref,
            )
        except Exception:
            default_logger.exception("trajectory websocket publish failed")

    trajectory_service().add_commit_listener(_publish)
    _TRAJECTORY_WS_INSTALLED = True


@dataclass(frozen=True)
class GatewayServices:
    """Explicit dependencies shared by WebSocket transport and HTTP routes."""

    http: GatewayHTTPHandler
    endpoint: WebUIGatewayEndpoint
    settings: WebUISettingsServices
    tokens: GatewayTokenStore
    media: WebUIMediaGateway
    ingress: WebUIIngressPolicy
    transcripts: WebUITranscriptRecorder
    workspaces: WebUIWorkspaceController
    temporary_chats: WebUITemporaryChats
    session_projection: WebUISessionProjection
    session_manager: SessionManager | None
    cron_service: CronService | None
    local_trigger_store: LocalTriggerStore | None
    cron_pending_job_ids: Callable[[str], set[str]] | None
    local_trigger_pending_ids: Callable[[str], set[str]] | None
    team_service: TeamService | None = None
    team_operations: TeamSettingsOperations | None = None
    subagent_execution_repository: ExecutionRepository | None = None
    subagent_execution_operations: SubagentExecutionSettingsOperations | None = None
    team_bindings: TeamBindingStore | None = None
    team_turns: TeamLeaderTurns | None = None
    #: 评估服务用的团队执行回调（进程内复用团队栈）；没有团队栈时为 None。
    evaluation_team_runner: Any | None = None
    # 文章 ↔ 会话绑定（``bind_writing_session``）；未接团队栈时仍可绑定（只是没有运行）。
    writing_sessions: WritingSessionBinder | None = None
    writing_team_id: str | None = None


def project_scope_provider() -> Callable[[], list[dict[str, str]]]:
    """侧栏「项目」列表 → 运行时记忆的工作区选项。

    以侧栏登记的 ``project_entries`` 为准（用户在那里加过项目），而不是从
    记忆表反推：新项目还没写过任何记忆时也要能选到。
    """
    def provider() -> list[dict[str, str]]:
        from threadkeep.memory.provenance import memory_workspace_id, workspace_from_path
        from threadkeep.webui.sidebar_state import read_webui_sidebar_state

        try:
            entries = read_webui_sidebar_state().get("project_entries") or []
        except Exception:  # noqa: BLE001 - 目录只是展示
            return []
        out: dict[str, str] = {}
        for entry in entries:
            path = entry.get("path") if isinstance(entry, dict) else None
            if not isinstance(path, str) or not path:
                continue
            try:
                workspace_id = memory_workspace_id(path)
                name = str(entry.get("name") or workspace_from_path(path)["name"])
            except Exception:  # noqa: BLE001
                continue
            out.setdefault(workspace_id, name)
        return [{"id": wid, "name": name} for wid, name in out.items()]

    return provider


def build_memory_operations(
    *,
    workspace_id: str,
    workspace_path: Path,
    session_metadata: Callable[[str], dict[str, Any] | None] | None = None,
    project_scopes: Callable[[], list[dict[str, str]]] | None = None,
    document_project_scopes: Callable[[], list[dict[str, str]]] | None = None,
) -> MemorySettingsOperations:
    """Wire the real ``memory_api`` actions to a workspace-scoped database."""
    services = MemoryServices.for_workspace(
        workspace_id,
        workspace_path,
        session_metadata=session_metadata,
        project_scopes=project_scopes,
    )
    document_service_ref: list[ProjectDocumentService | None] = [None]
    document_scopes = document_project_scopes or project_scopes or registered_project_scopes

    def document_service() -> ProjectDocumentService:
        service = document_service_ref[0]
        if service is None:
            service = ProjectDocumentService(
                workspace_path=workspace_path,
                project_scopes=document_scopes,
            )
            document_service_ref[0] = service
        return service

    def document_workspaces() -> dict[str, Any]:
        try:
            return {"items": list(document_scopes())}
        except Exception as exc:  # noqa: BLE001 - project directory is optional
            default_logger.warning("project document scopes unavailable: {}", exc)
            return {"items": []}

    def document_operation(
        operation: Callable[..., dict[str, Any]], **kwargs: Any
    ) -> dict[str, Any]:
        try:
            return operation(document_service(), **kwargs)
        except (OSError, sqlite3.Error) as exc:
            raise WebUISettingsError(
                "project document store is unavailable; retry in a moment",
                status=503,
            ) from exc
    return MemorySettingsOperations(
        list_memories=partial(memory_api.list_memories_payload, services),
        list_memories_by_session=partial(
            memory_api.list_memories_by_session_payload, services
        ),
        search_memories=partial(memory_api.search_memories_payload, services),
        fetch_memory=partial(memory_api.fetch_memory_payload, services),
        fetch_stats=partial(memory_api.stats_payload, services),
        create_memory=partial(memory_api.create_memory, services),
        update_memory=partial(memory_api.update_memory, services),
        delete_memory=partial(memory_api.delete_memory, services),
        review_memory=partial(memory_api.mark_memory_reviewed, services),
        restore_memory=partial(memory_api.restore_memory, services),
        list_memory_changes=partial(memory_api.list_memory_changes, services),
        # reindex/sync 不注入 indexer/vector_runtime：由 memory_api 内部 fallback
        # 到进程级单例（get_active_indexer / get_active_store），与写路径钩子同构，
        # 规避双 VectorStore 撞 ChromaDB 内部 sqlite 锁。
        reindex_vector=partial(memory_api.reindex_vector, services),
        sync_vector=partial(memory_api.sync_vector, services),
        refresh_memory_md=partial(memory_api.refresh_memory_md, services),  # 🆕 WU-4
        get_memory_md_content=partial(memory_api.get_memory_md_content, services),  # 🆕 WU-6
        semantic_recall=partial(memory_api.semantic_recall_payload, services),
        semantic_graph=partial(memory_api.semantic_graph_payload, services),
        semantic_related=partial(memory_api.semantic_related_payload, services),
        semantic_entities=partial(memory_api.semantic_entities_payload, services),
        runtime_memory_list=partial(memory_api.runtime_memory_list_payload, services),
        runtime_memory_upsert=partial(memory_api.runtime_memory_upsert_payload, services),
        runtime_memory_delete=partial(memory_api.runtime_memory_delete_payload, services),
        runtime_memory_for_session=partial(
            memory_api.runtime_memory_for_session_payload, services
        ),
        project_documents_workspaces=document_workspaces,
        project_documents_list=partial(document_operation, project_documents_api.list_project_documents),
        project_document_detail=partial(document_operation, project_documents_api.project_document_detail),
        project_document_create=partial(document_operation, project_documents_api.create_project_document),
        project_document_update=partial(document_operation, project_documents_api.update_project_document),
        project_document_archive=partial(document_operation, project_documents_api.archive_project_document),
        project_document_delete=partial(document_operation, project_documents_api.delete_project_document),
    )


def build_writing_operations(
    *,
    workspace_id: str,
    workspace_path: Path,
    database: WritingDatabase | None = None,
) -> WritingSettingsOperations:
    """Wire the real ``writing_api`` actions to a workspace-scoped article store.

    与 ``build_memory_operations`` 同签名同风格：一个 gateway 进程绑定一个
    ``workspace_path``，文章库落在 ``<workspace>/writing/state.db``。七个入口
    全部预绑定 services，handler 只传业务参数（契约 §4/§5 的字段）。
    """
    services = WritingServices.for_workspace(
        workspace_id, workspace_path, database=database
    )
    return WritingSettingsOperations(
        list_articles=partial(writing_api.list_articles, services),
        fetch_article=partial(writing_api.fetch_article, services),
        create_article=partial(writing_api.create_article, services),
        save_article=partial(writing_api.save_article, services),
        duplicate_article=partial(writing_api.duplicate_article, services),
        delete_article=partial(writing_api.delete_article, services),
        undo_change=partial(writing_api.undo_change, services),
    )


def build_writing_collab_operations(
    *,
    workspace_id: str,
    workspace_path: Path,
    runner: Any | None = None,
    database: WritingDatabase | None = None,
) -> WritingCollabSettingsOperations:
    """Wire the collaboration payload layer to a workspace-scoped writing store.

    与 ``build_writing_operations`` 同签名同风格：协作库就是写作库
    （``<workspace>/writing/state.db``，协作表由 ``CollabRepository`` 幂等补建）。

    ``runner`` 是执行栈（``threadkeep.writing.collab.runner.CollabRunner``，WU-08）：
    它只以 Protocol 依赖注入，本模块**不 import** runner，因此 runner 未落地时
    装配仍然可用（读动作、``apply`` / ``undo`` 不需要执行栈；控制动作回 503
    ``writing collaboration service is not configured``）。
    """
    shared = database if database is not None else WritingDatabase(Path(workspace_path))
    services = WritingCollabServices.for_workspace(workspace_id, shared, runner)
    return WritingCollabSettingsOperations(
        get_collaboration=partial(writing_collab_api.fetch_collaboration, services),
        get_artifact=partial(writing_collab_api.fetch_artifact, services),
        start=partial(writing_collab_api.start_collaboration, services),
        reply=partial(writing_collab_api.reply_collaboration, services),
        confirm=partial(writing_collab_api.confirm_handoff, services),
        cancel=partial(writing_collab_api.cancel_collaboration, services),
        retry=partial(writing_collab_api.retry_collaboration, services),
        apply=partial(writing_collab_api.apply_suggestion, services),
        undo=partial(writing_collab_api.undo, services),
    )


def build_writing_collab_runner(
    *,
    workspace_path: Path,
    team_service: TeamService,
    team_turns: TeamLeaderTurns,
    bus: MessageBus,
    model_id: Callable[[], str | None] | None = None,
    session_manager: Any | None = None,
    channel_name: str = "websocket",
    database: WritingDatabase | None = None,
    logger: Any = default_logger,
) -> Any:
    """装配协作执行栈：``TeamWritingPort`` + envelope 出口 + ``CollabRunner``。

    只在这个 gateway 确实有团队执行栈时调用（``team_turns is not None``）：没有执行栈
    时 ``build_writing_collab_operations(runner=None)`` 保持契约 §4 的 503
    ``writing collaboration service is not configured``，读动作与 ``apply``/``undo``
    照常可用 —— 绝不假装能起跑。

    **导入纪律**：本函数内部的一切 import 都是延迟的。``threadkeep.writing.builtin`` 与
    ``threadkeep.writing.collab.team_port`` 都会在导入期拉进 ``threadkeep.config.paths``，
    让 ``mock.patch("threadkeep.agent.tools.mcp.connect_mcp_servers")`` 这类按名 patch
    不可达（已有一个 WU 踩过，见 ``threadkeep/agents/store.py`` 的注释）。

    ``publish`` 把领域事件翻成契约 §5 的三类帧：帧的 ``chat_id`` 只能从协作行取
    （事件体里没有归属字段，客户端也不得影响归属），因此这里读一次协作行再把
    ``OutboundMessage`` 投进总线，交给既有的 WebUI 投影出口扇出。

    ``model_id`` 仍是「本批冻结的模型标识」的来源，只是**取值口径变了**：优先按协作会话
    （前缀由 ``threadkeep.webui.session_identity`` 拥有的协作会话键）解析出的 runtime，
    该会话没有 preset 或跑不起解析时才回落到
    这个零参回调（装配期的全局模型名）。批次 runtime 与冻结记录因此是同一份解析结果。
    """
    from threadkeep.agent.skills import SkillsLoader
    from threadkeep.bus.outbound_events import (
        WritingArtifactEvent,
        WritingCollabEvent,
        WritingHandoffEvent,
        outbound_message_for_event,
    )
    from threadkeep.writing.builtin import BuiltinAssetRegistry
    from threadkeep.writing.collab.envelope import EnvelopeArtifactSink
    from threadkeep.writing.collab.repository import CollabRepository
    from threadkeep.writing.collab.runner import CollabRunner, frozen_preparer
    from threadkeep.writing.collab.team_port import TeamWritingPort
    from threadkeep.writing.repository import ArticleRepository

    shared = database if database is not None else WritingDatabase(Path(workspace_path))
    repository = CollabRepository(shared)
    articles = ArticleRepository(shared)
    event_types: dict[str, Any] = {
        "writing_collab": WritingCollabEvent,
        "writing_artifact": WritingArtifactEvent,
        "writing_handoff": WritingHandoffEvent,
    }
    # 协作会话的模型 preset 是**唯一**的模型真相源（挂在会话 metadata 上）。装配层
    # 只负责把「按会话键解析」的能力递给批次端口与冻结准备，绝不新增任何模型字段。
    session_runtime_provider = getattr(team_turns, "session_runtime_provider", None)

    def _log_frozen_model_fallback(collaboration_id: str, error: Exception) -> None:
        logger.bind(
            event="writing_collab_frozen_session_model_failed",
            collaboration_id=collaboration_id,
            error_type=type(error).__name__,
        ).warning("frozen model resolution by collaboration session failed; using the default")

    def session_model_id(collaboration_id: str) -> str | None:
        """本批冻结的模型标识 = 该**协作会话**解析出的模型；取不到回 ``None``（回落全局）。

        会话键优先取协作行上的 ``session_key``（``CollabRunner`` 建行时写入、并且原样交给
        ``TeamWritingPort.start_batch``，所以冻结与实际起跑必然是同一个键）；老行缺该列时
        才按 ``<channel>:<chat_id>`` 拼。``chat_id`` 只能从协作行取（客户端不得影响归属）。
        会话 preset 失效时 ``runtime_for_session`` 自己回落默认（spec §4.4），这里只兜
        「会话层整个不可用」这类错误。
        """
        if session_runtime_provider is None or not collaboration_id:
            return None
        try:
            collaboration = repository.get_collaboration(collaboration_id)
        except Exception as error:  # noqa: BLE001 - 读不到协作行就回落全局模型名
            _log_frozen_model_fallback(collaboration_id, error)
            return None
        session_key = str(getattr(collaboration, "session_key", "") or "")
        if not session_key:
            chat_id = str(getattr(collaboration, "chat_id", "") or "")
            session_key = f"{channel_name}:{chat_id}" if chat_id else ""
        if not session_key:
            return None
        runtime, _source = resolve_session_runtime(
            session_key,
            session_runtime_provider=session_runtime_provider,
            fallback=None,
        )
        model = getattr(runtime, "model", None)
        if isinstance(model, str) and model.strip():
            return model.strip()
        return None

    def _log_publish_failure(task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.bind(event="writing_collab_frame_publish_failed").warning(
                f"writing collaboration frame publish failed: {error}"
            )

    def publish(name: str, body: Mapping[str, Any]) -> None:
        event_type = event_types.get(name)
        collaboration_id = str(body.get("collaboration_id") or "")
        if event_type is None or not collaboration_id:
            return
        collaboration = repository.get_collaboration(collaboration_id)
        message = outbound_message_for_event(
            channel=channel_name,
            chat_id=collaboration.chat_id,
            event=event_type(body=dict(body)),
        )
        task = asyncio.get_running_loop().create_task(bus.publish_outbound(message))
        task.add_done_callback(_log_publish_failure)

    # 冻结准备端口：``model_id`` 语义不变（仍是「本批冻结的模型标识」），只是来源从全局
    # 改成协作会话解析结果。``frozen_preparer`` 的 ``model_id`` 是零参回调（``_prepare_frozen``
    # 调用时不给 session_key），所以这里包一层：先照旧冻结，再按协作会话改写到同一份
    # ``FrozenContext``（``FrozenContext`` 是 frozen dataclass，用 ``replace`` 只换一个字段）。
    base_preparer = frozen_preparer(
        loader=SkillsLoader(Path(workspace_path)),
        model_id=model_id,
    )

    def session_frozen_preparer(
        *,
        recipe: Any = None,
        article_snapshot: Mapping[str, Any] | None = None,
        material_ids: Sequence[str] = (),
        collaboration_id: str = "",
        workspace_key: str = "",
        article_id: str = "",
        batch_id: str = "",
    ) -> Any:
        frozen = base_preparer(
            recipe=recipe,
            article_snapshot=dict(article_snapshot or {}),
            material_ids=tuple(material_ids or ()),
            collaboration_id=collaboration_id,
            workspace_key=workspace_key,
            article_id=article_id,
            batch_id=batch_id,
        )
        resolved = session_model_id(collaboration_id)
        if resolved and resolved != str(getattr(frozen, "model_id", "") or ""):
            frozen = replace(frozen, model_id=resolved)
        return frozen

    port = TeamWritingPort(
        service=team_service,
        workspace=Path(workspace_path),
        turns=team_turns,
        articles=articles,
        registry=BuiltinAssetRegistry(shared),
        session_store=session_manager,
        runtime_provider=getattr(team_turns, "runtime_provider", None),
        session_runtime_provider=session_runtime_provider,
        logger=logger,
    )
    runner = CollabRunner(
        repository=repository,
        workspace_key=shared.workspace_key,
        articles=articles,
        team=port,
        artifacts=EnvelopeArtifactSink(
            repository=repository,
            teams=team_service.repository,
            articles=articles,
            workspace_key=shared.workspace_key,
            logger=logger,
        ),
        preparer=session_frozen_preparer,
        publisher=publish,
        logger=logger,
    )
    # 团队事件 → 收口：端口构造时已 subscribe 调度器，sink 允许后置绑定。
    port.set_event_sink(runner.on_team_event)
    return runner


def build_identity_operations(
    *,
    workspace_id: str,
    workspace_path: Path,
) -> IdentitySettingsOperations:
    """Wire the real ``identity_api`` actions to a workspace-scoped store.

    Every callable arrives pre-bound: the handler passes business arguments
    (name/content/mode) only. ``MEMORY.md`` writes and reloads go through the
    workspace's ``MemoryLifecycle`` singleton, matching the write-path hook and
    avoiding a second ``VectorStore``.
    """
    services = MemoryServices.for_workspace(workspace_id, workspace_path)
    lifecycle = MemoryLifecycle.for_workspace(workspace_id, services)
    workspace = Path(workspace_path)
    return IdentitySettingsOperations(
        list_files=partial(identity_api.identity_list_files, workspace),
        read_file=partial(identity_api.identity_read_file, workspace),
        write_file=partial(
            identity_api.identity_write_file, workspace, lifecycle=lifecycle
        ),
        reload=partial(
            identity_api.identity_reload,
            refresh_memory_md=partial(memory_api.refresh_memory_md, services),
        ),
        list_presets=identity_api.identity_list_presets,
        get_active_persona=partial(identity_api.identity_get_active_persona, workspace),
        set_active_persona=partial(identity_api.identity_set_active_persona, workspace),
    )


def build_agents_operations(
    *,
    workspace_path: Path,
    load_config: Callable[[], Config] | None = None,
    team_reference_lookup: Callable[[str], list[str]] | None = None,
) -> AgentSettingsOperations:
    """Wire the real ``agents_api`` actions to a workspace-scoped store.

    ``load_config`` 只被 ``agents_catalog`` 消费（工具与模型描述符要读
    ``Config.tools`` / 模型预设），未注入时回落到进程级配置路径。

    ``team_reference_lookup`` 给删除动作用：被未归档团队引用的档案要 409
    ``AGENT_IN_USE_BY_TEAM``（契约 §3）。没注入时删除行为与团队存在与否无关。
    """
    workspace = Path(workspace_path)
    return AgentSettingsOperations(
        list_profiles=partial(agents_api.agents_list, workspace),
        save_profile=partial(agents_api.agents_save, workspace),
        delete_profile=partial(
            agents_api.agents_delete, workspace, team_reference_lookup=team_reference_lookup
        ),
        reset_profile=partial(agents_api.agents_reset, workspace),
        set_visibility=partial(agents_api.agents_visibility, workspace),
        list_catalog=partial(
            agents_api.agents_catalog,
            workspace,
            load_config=load_config or _load_config,
        ),
    )


def build_knowledge_operations(
    config: Config,
    *,
    workspace_id: str = "default",
) -> KnowledgeApi:
    """懒装配知识域（spec §13.1）。

    与 ``build_memory_operations`` 不同，这里**不**在装配期解析数据库路径：
    ``KnowledgeServices`` 保留 ``Config.knowledge``，真正的
    ``KnowledgeService``（进程级单例、单 worker 队列）在首个 WebUI 请求时才
    构建，``knowledge.enabled=false`` 时连库都不会打开。``workspace_id`` 是已
    认证 WebUI 上下文的工作区，payload 无法越过它。
    """
    from threadkeep.webui.knowledge_api import KnowledgeApi
    from threadkeep.webui.knowledge_services import KnowledgeServices

    return KnowledgeApi(
        KnowledgeServices(config=config.knowledge, workspace_id=workspace_id)
    )


def seed_writing_team(
    team_service: TeamService,
    *,
    logger: Any = default_logger,
) -> str | None:
    """幂等播种内置创作团队；失败只留日志，不影响普通聊天与团队管理。

    返回内置团队的**物理 ID**。用户同名团队由 allocator 协议避让，绝不被覆盖。
    """
    try:
        team_id = team_service.ensure_builtin_team(
            writing_team_template(),
            request_id=writing_team_seed_request_id(),
        )
    except Exception as error:  # noqa: BLE001 - 播种失败降级为「无写作团队」
        logger.bind(event="writing_team_seed_failed").warning(
            f"writing team seed failed: {error}"
        )
        return None
    if team_id is None:
        logger.bind(event="writing_team_seed_skipped").warning(
            "writing team seed skipped: builtin asset registry is not wired"
        )
    return team_id


def build_team_stack(
    *,
    workspace_path: Path,
    enabled: bool,
) -> tuple[TeamService, TeamSettingsOperations, TeamBindingStore]:
    """装配团队服务、handler operations 与空聊天的绑定暂存。

    ``enabled`` 只影响领域判断（关掉 → 503 ``TEAMS_DISABLED``），路由与 WS 白名单
    照常登记，这样客户端拿到的是明确错误码而不是 404。
    """
    service = teams_api.build_service(Path(workspace_path), enabled=enabled)
    recovery = teams_api.claim_team_writer(service)
    if service.writer_owned:
        default_logger.info(
            f"team writer acquired for {workspace_path}:"
            f" interrupted={len(recovery['interruptedRuns'])} pruned={len(recovery['prunedRuns'])}"
        )
    else:
        default_logger.warning(
            f"team writer busy for {workspace_path}; team scheduling is disabled in this gateway"
        )
    return (
        service,
        teams_api.build_team_operations(service),
        TeamBindingStore(service, now=time.monotonic),
    )


def build_team_eval_runner(
    *,
    team_service: Any,
    scheduler: Any,
    session_manager: Any | None = None,
    host: Any | None = None,
) -> Any:
    """把评估服务的「团队目标」接到 gateway 已有的团队执行栈（进程内，无独立服务）。

    评估侧只认一个回调：给 team_id 与 prompt，拿回 status/final_answer。
    这里用合成会话跑一次**真实 Leader 回合**，再从会话里取 Leader 的最后一条回答。

    只建运行记录不够：团队运行由 Leader 回合的钩子推进，没有回合就永远停在
    ``running``，评估只能等到超时。所以先按可见 turn_id 建运行，再借
    ``process_direct`` 跑同一 turn_id 的回合——注入点会用 ``open_run`` 命中这条运行。
    """
    import uuid

    from threadkeep.teams.models import TeamBinding
    from threadkeep.teams.turn import VISIBLE_TURN_ID_METADATA_KEY

    async def run(payload: dict[str, Any]) -> dict[str, Any]:
        team_id = str(payload.get("team_id") or "")
        try:
            team = team_service.repository.get_team(team_id)
        except Exception:  # noqa: BLE001 - 团队缺失/已归档统一按执行失败返回
            return {
                "status": "failed", "final_answer": None,
                "error": f"TEAM_NOT_FOUND:{team_id}",
            }
        if host is None:
            return {
                "status": "failed", "final_answer": None,
                "error": "TEAM_HOST_UNAVAILABLE",
            }
        token = uuid.uuid4().hex
        session_key = f"eval:{token}"
        binding = TeamBinding(
            team_id=team_id, team_revision=int(team.revision), team_name=str(team.name),
        )
        try:
            handle = await scheduler.start_run(
                binding=binding,
                chat_id=session_key,
                session_key=session_key,
                turn_id=token,
                internal_turn_id=token,
            )
        except Exception as exc:  # noqa: BLE001
            return {"status": "failed", "final_answer": None, "error": str(exc)}
        timeout_s = float(payload.get("timeout_s") or 1800)
        try:
            async with asyncio.timeout(timeout_s):
                await host.process_direct(
                    str(payload.get("prompt") or ""),
                    session_key=session_key,
                    channel="eval",
                    chat_id=session_key,
                    sender_id="eval",
                    extra_metadata={
                        SESSION_TEAM_BINDING_KEY: binding.to_dict(),
                        VISIBLE_TURN_ID_METADATA_KEY: token,
                    },
                )
        except TimeoutError:
            return {
                "status": "timed_out",
                "final_answer": _last_assistant_text(session_manager, session_key),
                "error": f"TEAM_RUN_TIMED_OUT:{timeout_s:g}s",
            }
        except Exception as exc:  # noqa: BLE001 - 回合异常按执行失败返回，不冒充完成
            return {"status": "failed", "final_answer": None, "error": str(exc)}
        snapshot = team_service.repository.get_run(handle.run_id)
        status = str(getattr(snapshot, "status", "") or "failed")
        final = _last_assistant_text(session_manager, session_key)
        return {
            "status": "succeeded" if status == "completed" else status,
            "final_answer": final,
            "error": None if status == "completed" else status,
        }

    return run


def _last_assistant_text(session_manager: Any | None, session_key: str) -> str | None:
    """取会话里最后一条 assistant 回答；拿不到就如实返回 None（评估侧会记人工复核）。"""
    if session_manager is None:
        return None
    try:
        session = session_manager.get_or_create(session_key)
    except Exception:  # noqa: BLE001
        return None
    for message in reversed(list(getattr(session, "messages", []) or [])):
        if message.get("role") == "assistant":
            return str(message.get("content") or "")
    return None


def build_gateway_services(
    *,
    config: WebSocketConfig,
    bus: MessageBus,
    session_manager: SessionManager | None,
    static_dist_path: Path | None,
    workspace_path: Path,
    default_restrict_to_workspace: bool,
    config_path: Path | None = None,
    runtime_model_name: Callable[[], str | None] | None,
    refresh_runtime_config: Callable[[], None] | None = None,
    runtime_surface: str,
    runtime_capabilities_overrides: dict[str, Any] | None,
    disabled_skills: set[str] | None = None,
    cron_service: CronService | None = None,
    local_trigger_store: LocalTriggerStore | None = None,
    cron_pending_job_ids: Callable[[str], set[str]] | None = None,
    local_trigger_pending_ids: Callable[[str], set[str]] | None = None,
    channel_feature_action: Callable[..., Any] | None = None,
    channel_runtime_status: Callable[[], dict[str, Any]] | None = None,
    mcp_runtime_status: Callable[[], Mapping[str, str]] | None = None,
    mcp_reload: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    skill_state_action: Callable[[set[str]], None] | None = None,
    recovery_action: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    team_host: Any | None = None,
    evaluation_passphrase: str = "",
    logger: Any = default_logger,
) -> GatewayServices:
    settings = WebUISettingsServices.create(
        config_path or get_config_path(),
        rename_model_preset=(
            session_manager.rename_model_preset
            if session_manager is not None
            else None
        ),
        refresh_runtime_config=refresh_runtime_config,
    )
    tokens = GatewayTokenStore()
    ingress = DEFAULT_WEBUI_INGRESS_POLICY
    minimum_frame_bytes = ingress.minimum_full_policy_frame_bytes()
    if config.max_message_bytes < minimum_frame_bytes:
        logger.warning(
            "WebSocket maxMessageBytes={} is below the WebUI ingress policy capacity={}; "
            "policy-valid messages may still hit the transport frame guard",
            config.max_message_bytes,
            minimum_frame_bytes,
        )
    media = WebUIMediaGateway(
        workspace_path=workspace_path,
        logger=logger,
        attachment_limits=ingress.attachments,
    )
    transcripts = WebUITranscriptRecorder(log=logger)
    workspaces = WebUIWorkspaceController(
        session_manager=session_manager,
        default_workspace=workspace_path,
        default_restrict_to_workspace=default_restrict_to_workspace,
    )
    temporary_chats = WebUITemporaryChats(
        bus=bus,
        session_manager=session_manager,
        workspaces=workspaces,
        logger=logger,
    )
    session_projection = WebUISessionProjection(session_manager, log=logger)
    # 团队栈要在 agents operations 之前装配：删除档案要问「还有未归档团队引用它吗」。
    team_service, team_operations, team_bindings = build_team_stack(
        workspace_path=workspace_path,
        # 回滚开关必须读字段本身：``bool(pydantic 模型实例)`` 恒真，会让
        # ``agents.teams.enabled=false`` 完全失效（契约 §4 的 503 TEAMS_DISABLED）。
        enabled=bool(settings.config.load().agents.teams.enabled),
    )
    # 写作域与团队栈共享同一个 SQLite 入口（进程内一把写锁），并先播种内置创作团队：
    # 团队管理里看到的「创作团队」就是下面绑定会话用的同一个物理记录。
    writing_database = WritingDatabase(Path(workspace_path))
    writing_database.ensure_schema()
    writing_team_id = seed_writing_team(team_service, logger=logger)

    def resolve_writing_team() -> dict[str, Any]:
        if writing_team_id is None:
            raise RuntimeError("writing team is not seeded")
        definition = team_service.repository.get_team(writing_team_id)
        return {
            "team_id": definition.id,
            "team_revision": definition.revision,
            "team_name": definition.name,
        }

    writing_sessions = WritingSessionBinder(
        writing_database,
        # SessionManager 的 save() 收具体 Session，与结构协议参数类型窄一档；
        # 运行时鸭子类型成立，会话绑定只用到 get_or_create/save/metadata。
        cast(SessionStoreLike | None, session_manager),
        team_resolver=resolve_writing_team if writing_team_id is not None else None,
        session_key_for=webui_session_key,
    )
    # 写作扩展只认已播种的物理团队 ID；克隆团队因此拿不到写作工具（契约 §3）。
    writing_extension = (
        WritingRunExtension(
            db=writing_database,
            binder=writing_sessions,
            team_ids=lambda: {writing_team_id} if writing_team_id else set(),
            publish_change=lambda chat_id, body: publish_writing_changed(
                bus=bus,
                channel_name="websocket",
                chat_id=chat_id,
                body=body,
            ),
            logger_=logger,
        )
        if writing_team_id is not None
        else None
    )
    # 团队执行栈要有宿主（子执行器/工具目录/默认运行时）才能装配；CLI 或测试构造的
    # gateway 没有 host 时留 None，普通聊天路径完全不受影响。
    team_turns = (
        build_team_turns(
            service=team_service,
            host=team_host,
            workspace=workspace_path,
            run_extension=writing_extension,
        )
        if team_host is not None
        else None
    )
    if team_turns is not None:
        # 取消/重试要碰调度器里的活句柄，所以控制动作只能在执行栈装好之后接上；
        # 没装执行栈的 gateway（CLI/测试）保持 503「未接线」。
        team_operations = teams_api.with_team_controller(
            team_operations,
            TeamRunController(
                service=team_service,
                scheduler=team_turns.scheduler,
                runtime_provider=team_turns.runtime_provider or (lambda: None),
                session_runtime_provider=team_turns.session_runtime_provider,
                preset_resolver=team_turns.preset_resolver,
                workspace=workspace_path,
            ),
        )
    # 协作执行栈：与团队栈同生共死。没有执行栈时 runner=None → 控制动作 503（契约 §4），
    # 读动作与 apply/undo 仍然可用（它们本来就不需要执行栈）。
    collab_runner = (
        build_writing_collab_runner(
            workspace_path=workspace_path,
            team_service=team_service,
            team_turns=team_turns,
            bus=bus,
            model_id=runtime_model_name,
            session_manager=session_manager,
            database=writing_database,
        )
        if team_turns is not None
        else None
    )
    subagent_execution_repository = getattr(
        getattr(team_host, "subagents", None), "execution_ledger", None,
    )
    subagent_execution_operations = build_subagent_execution_operations(
        subagent_execution_repository,
    )
    from threadkeep.trajectory import trajectory_service
    from threadkeep.webui.trajectory_routes import build_trajectory_operations

    def _trajectory_workspace(session_id: str) -> str | None:
        try:
            return str(workspaces.scope_for_session_key(session_id).project_path)
        except Exception:
            return str(workspace_path)

    trajectory_operations = build_trajectory_operations(
        trajectory_service(), _trajectory_workspace,
    )
    _install_trajectory_ws(bus)

    http = GatewayHTTPHandler(
        config=config,
        session_manager=session_manager,
        static_dist_path=static_dist_path,
        runtime_model_name=runtime_model_name,
        runtime_surface=runtime_surface,
        runtime_capabilities_overrides=runtime_capabilities_overrides,
        bus=bus,
        tokens=tokens,
        media=media,
        ingress=ingress,
        workspaces=workspaces,
        settings=settings,
        skills_workspace_path=workspace_path,
        disabled_skills=disabled_skills,
        evaluation_passphrase=evaluation_passphrase,
        subagent_execution_operations=subagent_execution_operations,
        memory_operations=build_memory_operations(
            workspace_id="default",
            workspace_path=workspace_path,
            session_metadata=(
                session_manager.read_session_metadata if session_manager is not None else None
            ),
            project_scopes=project_scope_provider(),
            document_project_scopes=registered_project_scopes,
        ),
        identity_operations=build_identity_operations(
            workspace_id="default",
            workspace_path=workspace_path,
        ),
        agents_operations=build_agents_operations(
            workspace_path=workspace_path,
            # 用 gateway 自己的配置路径，不要读进程级的默认配置路径。
            load_config=settings.config.load,
            team_reference_lookup=team_service.teams_referencing_profile,
        ),
        writing_operations=build_writing_operations(
            workspace_id="default",
            workspace_path=workspace_path,
            database=writing_database,
        ),
        writing_collab_operations=build_writing_collab_operations(
            workspace_id="default",
            workspace_path=workspace_path,
            runner=collab_runner,
            database=writing_database,
        ),
        knowledge_operations=(
            build_knowledge_operations(config, workspace_id="default")
            if getattr(config, "knowledge", None) is not None
            else None
        ),
        team_operations=team_operations,
        team_bindings=team_bindings,
        cron_service=cron_service,
        local_trigger_store=local_trigger_store,
        cron_pending_job_ids=cron_pending_job_ids,
        local_trigger_pending_ids=local_trigger_pending_ids,
        channel_feature_action=channel_feature_action,
        channel_runtime_status=channel_runtime_status,
        mcp_runtime_status=mcp_runtime_status,
        mcp_reload=mcp_reload,
        skill_state_action=skill_state_action,
        recovery_action=recovery_action,
        log=logger,
    )
    http.settings_routes.configure_subagent_execution_operations(
        subagent_execution_operations,
    )
    http.settings_routes.configure_trajectory_operations(trajectory_operations)
    endpoint = WebUIGatewayEndpoint(config=config, http=http, tokens=tokens)
    return GatewayServices(
        http=http,
        endpoint=endpoint,
        settings=settings,
        tokens=tokens,
        media=media,
        ingress=ingress,
        transcripts=transcripts,
        workspaces=workspaces,
        temporary_chats=temporary_chats,
        session_projection=session_projection,
        session_manager=session_manager,
        cron_service=cron_service,
        evaluation_team_runner=(
            build_team_eval_runner(
                team_service=team_service,
                scheduler=team_turns.scheduler,
                session_manager=session_manager,
                host=team_host,
            )
            if team_turns is not None else None
        ),
        local_trigger_store=local_trigger_store,
        cron_pending_job_ids=cron_pending_job_ids,
        local_trigger_pending_ids=local_trigger_pending_ids,
        team_service=team_service,
        team_operations=team_operations,
        subagent_execution_repository=subagent_execution_repository,
        subagent_execution_operations=subagent_execution_operations,
        team_bindings=team_bindings,
        team_turns=team_turns,
        writing_sessions=writing_sessions,
        writing_team_id=writing_team_id,
    )
