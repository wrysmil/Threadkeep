"""Application orchestration for typed WebUI WebSocket commands."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from loguru import logger
from websockets.asyncio.server import ServerConnection

from threadkeep.agents.catalog import is_valid_agent_id
from threadkeep.agents.store import AgentStore, AgentStoreError
from threadkeep.bus.events import INBOUND_META_USER_SHELL
from threadkeep.command.builtin import USER_SHELL_COMMAND, builtin_command_starts_agent_turn
from threadkeep.runtime_context import (
    RUNTIME_CONTEXT_INPUT_META,
    WEBUI_QUOTE_METADATA,
    RuntimeContextBlock,
    webui_quote_runtime_context,
)
from threadkeep.security.workspace_access import (
    WORKSPACE_SCOPE_METADATA_KEY,
    WorkspaceScopeError,
)
from threadkeep.session.model_selection import SESSION_REASONING_EFFORT_METADATA_KEY
from threadkeep.session.webui_turns import (
    clear_websocket_turn_if_current,
    clear_websocket_turns,
    register_queued_websocket_turn_if_idle,
    websocket_turn_id,
    websocket_turn_wall_started_at,
)
from threadkeep.teams.binding import SESSION_TEAM_BINDING_KEY, TeamBindingExpired
from threadkeep.teams.models import TeamBinding
from threadkeep.utils.helpers import safe_filename
from threadkeep.webui.cli_apps_api import normalize_cli_app_mentions
from threadkeep.webui.forking import handle_webui_fork_chat
from threadkeep.webui.gateway_services import GatewayServices
from threadkeep.webui.mcp_presets_api import normalize_mcp_preset_mentions
from threadkeep.webui.metadata import (
    AGENT_PROFILE_METADATA_KEY,
    WEBSOCKET_TURN_OWNER_METADATA_KEY,
    WEBUI_TURN_METADATA_KEY,
)
from threadkeep.webui.outbound_wire import (
    encode_terminal_list_result,
    encode_terminal_started,
)
from threadkeep.webui.pty_terminal import SHELL_NAME_RE
from threadkeep.webui.session_access import (
    SessionMention,
    WebuiSessionAccess,
    session_mentions_runtime_context,
)
from threadkeep.webui.session_identity import (
    WEBUI_SESSION_STORAGE_PREFIX,
    is_valid_webui_chat_id,
    webui_session_key,
)
from threadkeep.webui.sidebar_state import write_webui_sidebar_state
from threadkeep.webui.teams_routes import translate
from threadkeep.webui.temporary_chats import TemporaryChatError
from threadkeep.webui.transcription_ws import webui_transcription_event
from threadkeep.writing.repository import ArticleNotFound
from threadkeep.writing.run_extension import WRITING_CONTEXT_KEY

_WEBUI_REQUEST_CACHE_TTL_S = 5 * 60.0
_WEBUI_REQUEST_CACHE_MAX = 256
_TERMINAL_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MAX_TERMINAL_WRITE_CHARS = 64_000
_MAX_TEAM_ID_CHARS = 128
_MAX_ARTICLE_ID_CHARS = 128
# 选区只作为本轮提示上下文，不参与写入区间；仍然要限长，避免把整篇正文塞进 metadata。
_MAX_SELECTION_CHARS = 20_000
_MAX_SELECTION_CONTEXT_CHARS = 2_000
_WRITING_TASKS = frozenset({
    "ask", "rewrite", "expand", "condense", "outline", "material", "draft",
})

# 动作名只是白名单表的键，未登记一律 404；所以这里放行 camelCase 段（契约 §5 的
# teamRuns.cancel / teamTasks.cancel），不放宽别的：仍不许空格、斜杠或超过 128 字符。
_WEBUI_ACTION_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_.]{0,127}")


def is_webui_mutation_action(action: object) -> bool:
    return isinstance(action, str) and _WEBUI_ACTION_RE.fullmatch(action) is not None


def _team_selection(envelope: dict[str, Any]) -> tuple[str | None, int | None, str | None]:
    """读 ``new_chat`` 的团队选择，返回 ``(team_id, team_revision, 非法提示)``。

    没带 team_id 就是普通聊天（契约 §4）；省略 team_revision 时交服务端解析最新修订。
    这里只做形状检查——团队是否存在、能不能用由服务端准入检查决定，客户端说的不算。
    """
    raw_id = envelope.get("team_id")
    if raw_id is None:
        return None, None, None
    if not isinstance(raw_id, str):
        return None, None, "TEAM_INVALID team_id must be a string"
    team_id = raw_id.strip()
    if not team_id or len(team_id) > _MAX_TEAM_ID_CHARS:
        return None, None, "TEAM_INVALID team_id must be a non-empty id"
    raw_revision = envelope.get("team_revision")
    if raw_revision is None:
        return team_id, None, None
    if isinstance(raw_revision, bool) or not isinstance(raw_revision, int) or raw_revision < 1:
        return None, None, "TEAM_INVALID team_revision must be a positive integer"
    return team_id, raw_revision, None


def normalize_agent_selection(
    raw: object,
    workspace: Path,
) -> tuple[str | None, str | None]:
    """归一化消息信封里的 ``agent``，返回 ``(agent_id, 拒绝码)``。

    id 必须是合法档案名且在该工作区真实存在；客户端说了不算，避免把任意
    字符串带进运行时的档案查找路径。拒绝码直接作为 WebUI ``error`` 事件
    的 ``detail`` 回给前端。
    """
    if not isinstance(raw, str):
        return None, "invalid_agent"
    agent_id = raw.strip()
    if not agent_id or not is_valid_agent_id(agent_id):
        return None, "invalid_agent"
    try:
        AgentStore(workspace).get_profile(agent_id)
    except AgentStoreError:
        return None, "agent_not_found"
    return agent_id, None


@dataclass(frozen=True)
class WebUIRequestResult:
    result: Any = None
    status: int | None = None
    message: str | None = None
    code: str | None = None


@dataclass
class WebUIRequestOperation:
    action: str
    payload_digest: bytes
    task: asyncio.Task[WebUIRequestResult]
    completed_at: float | None = None


class WebUICommandTransport(Protocol):
    """Typed transport capabilities consumed by WebUI command orchestration."""

    def is_allowed(self, sender_id: str) -> bool: ...

    def webui_subscribers(self, chat_id: str) -> tuple[ServerConnection, ...]: ...

    def webui_connection_chats(self, connection: ServerConnection) -> tuple[str, ...]: ...

    def webui_default_chat(self, connection: ServerConnection) -> str | None: ...

    def webui_attach(self, connection: ServerConnection, chat_id: str) -> None: ...

    def webui_trajectory_subscribe(
        self, connection: ServerConnection, chat_id: str,
    ) -> None: ...

    def webui_trajectory_unsubscribe(
        self, connection: ServerConnection, chat_id: str,
    ) -> None: ...

    def webui_detach(self, connection: ServerConnection, chat_id: str) -> None: ...

    def webui_clear_connection_default(self, connection: ServerConnection) -> None: ...

    def webui_clear_stream_buffers(self, chat_id: str) -> None: ...

    async def webui_hydrate(self, chat_id: str) -> None: ...

    async def webui_send_event(
        self,
        connection: ServerConnection,
        event: str,
        **fields: Any,
    ) -> None: ...

    async def webui_send_raw(
        self,
        connection: ServerConnection,
        raw: str,
        *,
        label: str = "",
    ) -> None: ...

    async def webui_dispatch_message(
        self,
        *,
        sender_id: str,
        chat_id: str,
        content: str,
        media: list[str] | None,
        metadata: dict[str, Any],
        is_dm: bool,
        session_key: str | None,
        require_existing_session: bool,
    ) -> None: ...

    async def send_session_updated(
        self,
        chat_id: str,
        *,
        scope: str | None = None,
    ) -> None: ...


class WebUICommandRouter:
    """Own WebUI command semantics while a transport host owns raw connections."""

    def __init__(self, transport: WebUICommandTransport, gateway: GatewayServices) -> None:
        self._transport = transport
        self.gateway = gateway
        self._http_router = gateway.http
        self._media = gateway.media
        self._ingress = gateway.ingress
        self._transcripts = gateway.transcripts
        self._workspaces = gateway.workspaces
        self._temporary_chats = gateway.temporary_chats
        self._session_projection = gateway.session_projection
        self._team_bindings = gateway.team_bindings
        self._webui_connections = gateway.endpoint.webui_connections
        self._session_access = (
            WebuiSessionAccess(gateway.session_manager)
            if gateway.session_manager is not None
            else None
        )
        self.request_tasks: dict[
            tuple[ServerConnection, str],
            asyncio.Task[None],
        ] = {}
        self.request_operations: dict[str, WebUIRequestOperation] = {}
        self.request_locks: dict[ServerConnection, asyncio.Lock] = {}
        self._terminal_bridge_instance: Any | None = None

    def workspace_controls_available(self, connection: ServerConnection) -> bool:
        return self._http_router.workspace_controls_available(connection)

    async def send_webui_protocol_error(
        self,
        connection: ServerConnection,
        detail: str,
    ) -> None:
        await self._transport.webui_send_event(connection, "error", detail=detail)

    async def attach_webui_fork(
        self,
        connection: ServerConnection,
        *,
        fork_id: str,
        fork_key: str,
    ) -> None:
        scope = self._workspaces.scope_for_session_key(fork_key)
        self._transport.webui_attach(connection, fork_id)
        await self._transport.webui_send_event(
            connection,
            "attached",
            chat_id=fork_id,
            **self._session_projection.attach_fields(fork_key),
        )
        await self._transport.webui_send_event(
            connection,
            "session_updated",
            chat_id=fork_id,
            scope="metadata",
            workspace_scope=scope.payload(),
        )
        await self._transport.webui_hydrate(fork_id)

    async def discard_owned_chat(
        self,
        connection: ServerConnection,
        chat_id: str,
    ) -> None:
        await self._temporary_chats.discard(connection, chat_id)
        self._transport.webui_detach(connection, chat_id)
        clear_websocket_turns(chat_id)
        self._transport.webui_clear_stream_buffers(chat_id)

    async def cleanup_connection(self, connection: ServerConnection) -> None:
        """Release command-owned state associated with one transport connection."""
        chat_ids = self._transport.webui_connection_chats(connection)
        for chat_id in chat_ids:
            if self._temporary_chats.owns(connection, chat_id):
                await self.discard_owned_chat(connection, chat_id)
            else:
                self._transport.webui_detach(connection, chat_id)
        for chat_id in self._temporary_chats.chat_ids_for_owner(connection):
            await self.discard_owned_chat(connection, chat_id)
        self._transport.webui_clear_connection_default(connection)
        self.gateway.endpoint.discard_connection(connection)
        self.discard_request_lock_if_idle(connection)

    async def broadcast_webui_event(self, event: str, **fields: Any) -> None:
        for connection in tuple(self._webui_connections):
            await self._transport.webui_send_event(connection, event, **fields)

    async def broadcast_user_message(
        self,
        origin: ServerConnection,
        chat_id: str,
        text: str,
        *,
        turn_id: str | None,
        starts_turn: bool,
        media_paths: list[str],
        media_names: list[str | None],
        cli_apps: list[dict[str, Any]],
        mcp_presets: list[dict[str, Any]],
        session_mentions: list[SessionMention],
    ) -> None:
        body: dict[str, Any] = {
            "event": "user_message",
            "chat_id": chat_id,
            "text": text,
            "starts_turn": starts_turn,
        }
        if turn_id is not None:
            body["turn_id"] = turn_id
        media = self._media.augment_transcript_user_media(media_paths)
        for attachment, name in zip(media, media_names, strict=False):
            if name:
                attachment["name"] = name
        if media:
            body["media_urls"] = media
        if cli_apps:
            body["cli_apps"] = cli_apps
        if mcp_presets:
            body["mcp_presets"] = mcp_presets
        if session_mentions:
            body["session_mentions"] = session_mentions
        active_turn_id = websocket_turn_id(chat_id)
        if active_turn_id is not None:
            body["active_turn_id"] = active_turn_id
        started_at = websocket_turn_wall_started_at(chat_id)
        if active_turn_id is not None and started_at is not None:
            body["started_at"] = started_at
        raw = json.dumps(body, ensure_ascii=False)
        for connection in self._transport.webui_subscribers(chat_id):
            if connection is not origin:
                await self._transport.webui_send_raw(connection, raw, label=" user_message ")

    async def workspace_scope_or_error(
        self,
        connection: ServerConnection,
        resolver: Callable[[], Any],
        *,
        chat_id: str | None = None,
        turn_id: str | None = None,
    ) -> Any | None:
        try:
            return resolver()
        except WorkspaceScopeError as exc:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="workspace_scope_rejected",
                reason=exc.message,
                **({"chat_id": chat_id} if chat_id else {}),
                **({"turn_id": turn_id} if turn_id else {}),
            )
            return None

    async def _stage_team_binding(
        self,
        connection: ServerConnection,
        chat_id: str,
        *,
        team_id: str,
        team_revision: int | None,
    ) -> TeamBinding | None:
        """服务端暂存新聊天的团队绑定；失败时回契约错误码，聊天不会建成。

        只暂存不落盘（契约 §4 的懒创建）：绑定要等首条消息写进会话元数据后才启动 Leader。
        """
        store = self._team_bindings
        if store is None:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="TEAMS_DISABLED team support is not wired",
            )
            return None
        try:
            return await asyncio.to_thread(
                store.stage,
                chat_id=chat_id,
                team_id=team_id,
                revision=team_revision,
            )
        except Exception as exc:  # 领域异常 → 契约 §4 错误码；内部细节只进日志
            status, message = translate(exc)
            logger.warning("team staging failed for a new chat: {} {}", status, message)
            await self._transport.webui_send_event(connection, "error", detail=message)
            return None

    async def _reject_expired_team_binding(
        self,
        connection: ServerConnection,
        chat_id: str,
    ) -> bool:
        """空聊天重连时暂存已失效 → 报 ``TEAM_BINDING_EXPIRED`` 要求重选（契约 §4）。

        只认「暂存过、但已过期」这一种状态：普通聊天从来没暂存过，已经绑定的会话在首条
        消息时就取走了暂存，两者都不该收到这个错误，也就都不该被它拦住。
        """
        store = self._team_bindings
        if store is None:
            return False
        expired = store.expired_binding(chat_id)
        if expired is None:
            return False
        await self._transport.webui_send_event(
            connection,
            "error",
            detail=f"TEAM_BINDING_EXPIRED chat_id={chat_id}",
            chat_id=chat_id,
            team_name=expired.team_name,
        )
        return True

    async def _claim_team_binding(self, chat_id: str) -> TeamBinding | None:
        """取走本聊天待生效的绑定；过期时抛出 ``TeamBindingExpired`` 由调用方拦住消息。"""
        store = self._team_bindings
        if store is None:
            return None
        return await asyncio.to_thread(store.claim, chat_id)

    async def dispatch(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        """Execute one typed WebUI command."""
        command_type = envelope.get("type")
        if command_type == "webui_request":
            await self.start_webui_request(connection, envelope)
            return
        if command_type == "new_chat":
            new_id = str(uuid.uuid4())
            team_id, team_revision, team_rejection = _team_selection(envelope)
            if team_rejection is not None:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=team_rejection,
                )
                return
            scope = await self.workspace_scope_or_error(
                connection,
                lambda: self._workspaces.scope_for_new_chat(
                    envelope,
                    controls_available=self.workspace_controls_available(connection),
                ),
            )
            if scope is None:
                return
            self._workspaces.stage_scope(new_id, scope)
            binding: TeamBinding | None = None
            if team_id is not None:
                binding = await self._stage_team_binding(
                    connection,
                    new_id,
                    team_id=team_id,
                    team_revision=team_revision,
                )
                if binding is None:
                    # 准入不过就什么都不建：留下的草稿范围会被下一条普通消息误用。
                    self._workspaces.discard_draft_scope(webui_session_key(new_id))
                    return
            self._transport.webui_attach(connection, new_id)
            fields = self._session_projection.attach_fields(webui_session_key(new_id))
            fields["team_binding"] = binding.to_dict() if binding is not None else None
            await self._transport.webui_send_event(
                connection,
                "attached",
                chat_id=new_id,
                **fields,
            )
            await self._transport.webui_send_event(
                connection,
                "session_updated",
                chat_id=new_id,
                scope="metadata",
                workspace_scope=scope.payload(),
                team_binding=fields["team_binding"],
            )
            await self._transport.webui_hydrate(new_id)
            return
        if command_type == "new_temporary_chat":
            try:
                new_id = self._temporary_chats.create(
                    connection,
                    trusted_webui=connection in self._webui_connections,
                )
            except TemporaryChatError as exc:
                await self._transport.webui_send_event(connection, "error", detail=exc.detail)
                return
            self._transport.webui_attach(connection, new_id)
            await self._transport.webui_send_event(
                connection,
                "attached",
                chat_id=new_id,
                temporary=True,
            )
            return
        if command_type == "fork_chat":
            await handle_webui_fork_chat(self, connection, envelope)
            return
        if command_type == "bind_writing_session":
            await self._handle_bind_writing_session(connection, envelope)
            return
        if command_type == "discard_temporary_chat":
            chat_id = envelope.get("chat_id")
            if not is_valid_webui_chat_id(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid temporary chat_id",
                )
                return
            try:
                await self.discard_owned_chat(connection, chat_id)
            except TemporaryChatError as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=exc.detail,
                    chat_id=chat_id,
                )
            return
        if command_type in {"trajectory_subscribe", "trajectory_unsubscribe"}:
            chat_id = envelope.get("chat_id")
            if (
                not is_valid_webui_chat_id(chat_id)
                or chat_id not in self._transport.webui_connection_chats(connection)
            ):
                await self._transport.webui_send_event(
                    connection, "error", detail="invalid trajectory subscription",
                )
                return
            if command_type == "trajectory_subscribe":
                after_seq = envelope.get("after_seq", 0)
                if (
                    not isinstance(after_seq, int)
                    or isinstance(after_seq, bool)
                    or after_seq < 0
                ):
                    await self._transport.webui_send_event(
                        connection, "error", detail="invalid trajectory after_seq",
                    )
                    return
                self._transport.webui_trajectory_subscribe(connection, chat_id)
            else:
                self._transport.webui_trajectory_unsubscribe(connection, chat_id)
            return
        if command_type == "attach":
            chat_id = envelope.get("chat_id")
            if not is_valid_webui_chat_id(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid chat_id",
                )
                return
            try:
                self._temporary_chats.validate_attach(chat_id)
            except TemporaryChatError as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=exc.detail,
                    chat_id=chat_id,
                )
                return
            if await self._reject_expired_team_binding(connection, chat_id):
                return
            self._transport.webui_attach(connection, chat_id)
            await self._transport.webui_send_event(
                connection,
                "attached",
                chat_id=chat_id,
                **self._session_projection.attach_fields(webui_session_key(chat_id)),
            )
            await self._transport.webui_hydrate(chat_id)
            return
        if command_type == "set_sidebar_state":
            if connection not in self._webui_connections:
                await self._transport.webui_send_event(connection, "error", detail="access_denied")
                return
            state = envelope.get("state")
            if not isinstance(state, dict):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid_sidebar_state",
                )
                return
            try:
                saved_state = await asyncio.to_thread(
                    write_webui_sidebar_state,
                    cast(dict[str, Any], state),
                )
            except (OSError, ValueError):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid_sidebar_state",
                )
                return
            await self.broadcast_webui_event("sidebar_state_updated", state=saved_state)
            return
        if command_type == "set_workspace_scope":
            chat_id = envelope.get("chat_id")
            if not is_valid_webui_chat_id(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid chat_id",
                )
                return
            try:
                self._temporary_chats.validate_workspace_update(chat_id)
            except TemporaryChatError as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=exc.detail,
                    chat_id=chat_id,
                )
                return
            scope = await self.workspace_scope_or_error(
                connection,
                lambda: self._workspaces.scope_for_set_request(
                    envelope,
                    chat_id=chat_id,
                    chat_running=websocket_turn_wall_started_at(chat_id) is not None,
                    controls_available=self.workspace_controls_available(connection),
                ),
                chat_id=chat_id,
            )
            if scope is None:
                return
            self._workspaces.stage_scope(chat_id, scope)
            await self._transport.send_session_updated(chat_id, scope="metadata")
            await self._transport.webui_send_event(
                connection,
                "session_updated",
                chat_id=chat_id,
                scope="metadata",
                workspace_scope=scope.payload(),
            )
            return
        if command_type == "terminal_start":
            await self._handle_terminal_start(connection, client_id, envelope)
            return
        if command_type == "terminal_write":
            await self._handle_terminal_write(connection, client_id, envelope)
            return
        if command_type == "terminal_resize":
            await self._handle_terminal_resize(connection, client_id, envelope)
            return
        if command_type == "terminal_kill":
            await self._handle_terminal_kill(connection, client_id, envelope)
            return
        if command_type == "terminal_list":
            await self._handle_terminal_list(connection, client_id, envelope)
            return
        if command_type == "set_reasoning_effort":
            await self._handle_set_reasoning_effort(connection, envelope)
            return
        if command_type == "transcribe_audio":
            event, payload = await webui_transcription_event(
                envelope,
                config_path=self.gateway.settings.config.path,
            )
            await self._transport.webui_send_event(connection, event, **payload)
            return
        if command_type == "question_answer":
            await self._handle_question_answer(connection, envelope)
            return
        if command_type == "message":
            await self._dispatch_message(connection, client_id, envelope)
            return
        await self._transport.webui_send_event(
            connection,
            "error",
            detail=f"unknown type: {command_type!r}",
        )

    # -- terminal frames (contract 2026-10-11 §1) ----------------------------

    def _terminal_bridge(self) -> Any:
        if self._terminal_bridge_instance is None:
            from threadkeep.agent.tools.exec_session import ExecSessionManager
            from threadkeep.webui.pty_terminal import (
                DEFAULT_MAX_TERMINALS as _TERMINAL_MAX,
            )
            from threadkeep.webui.pty_terminal import create_terminal_bridge
            from threadkeep.webui.terminal_bridge import DEFAULT_TERMINAL_IDLE_TIMEOUT_S

            exec_config = None
            allow_local_service_access = True
            try:
                from threadkeep.config.loader import load_config

                config = load_config(self.gateway.settings.config.path)
                exec_config = config.tools.exec
                allow_local_service_access = config.tools.webui_allow_local_service_access
            except Exception:
                logger.warning(
                    "terminal bridge could not read exec config; using defaults"
                )
            manager = ExecSessionManager(
                max_sessions=_TERMINAL_MAX,
                idle_timeout=DEFAULT_TERMINAL_IDLE_TIMEOUT_S,
            )
            self._terminal_bridge_instance = create_terminal_bridge(
                manager,
                exec_config=exec_config,
                webui_allow_local_service_access=allow_local_service_access,
            )
        return self._terminal_bridge_instance

    def _terminal_publisher(self, chat_id: str) -> Callable[[dict[str, Any]], Any]:
        transport = self._transport

        async def publish(payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False)
            for connection in transport.webui_subscribers(chat_id):
                await transport.webui_send_raw(connection, raw, label=" terminal ")

        return publish

    async def _publish_terminal(
        self,
        chat_id: str,
        origin: ServerConnection,
        payload: dict[str, Any],
    ) -> None:
        """Fan a terminal event out to chat subscribers; the origin always receives it."""
        raw = json.dumps(payload, ensure_ascii=False)
        delivered: set[int] = set()
        for connection in self._transport.webui_subscribers(chat_id):
            delivered.add(id(connection))
            await self._transport.webui_send_raw(connection, raw, label=" terminal ")
        if id(origin) not in delivered:
            await self._transport.webui_send_raw(origin, raw, label=" terminal ")

    def _resolve_terminal_chat(
        self,
        connection: ServerConnection,
        raw_session_key: Any,
    ) -> str | None:
        if raw_session_key is not None:
            if not isinstance(raw_session_key, str):
                return None
            candidate = (
                raw_session_key[len(WEBUI_SESSION_STORAGE_PREFIX):]
                if raw_session_key.startswith(WEBUI_SESSION_STORAGE_PREFIX)
                else raw_session_key
            )
            if not is_valid_webui_chat_id(candidate):
                return None
            if candidate not in self._transport.webui_connection_chats(connection):
                return None
            return candidate
        default_chat = self._transport.webui_default_chat(connection)
        if isinstance(default_chat, str) and is_valid_webui_chat_id(default_chat):
            return default_chat
        chats = self._transport.webui_connection_chats(connection)
        if len(chats) == 1:
            return chats[0]
        return None

    def _validate_terminal_id(self, envelope: dict[str, Any]) -> str | None:
        terminal_id = envelope.get("terminal_id")
        if isinstance(terminal_id, str) and _TERMINAL_ID_RE.fullmatch(terminal_id):
            return terminal_id
        return None

    async def _terminal_access_error(
        self,
        connection: ServerConnection,
        detail: str,
        *,
        terminal_id: str | None = None,
    ) -> None:
        await self._transport.webui_send_event(
            connection,
            "error",
            detail=detail,
            **({"terminal_id": terminal_id} if terminal_id else {}),
        )

    async def _handle_terminal_start(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        if connection not in self._webui_connections or not self._transport.is_allowed(client_id):
            await self._terminal_access_error(connection, "access_denied")
            return
        terminal_id = self._validate_terminal_id(envelope)
        if terminal_id is None:
            await self._terminal_access_error(connection, "invalid_terminal_id")
            return
        chat_id = self._resolve_terminal_chat(connection, envelope.get("session_key"))
        if chat_id is None:
            await self._terminal_access_error(
                connection, "terminal_session_unavailable", terminal_id=terminal_id
            )
            return
        try:
            scope = self._workspaces.scope_for_session_key(webui_session_key(chat_id))
        except WorkspaceScopeError as exc:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="workspace_scope_rejected",
                reason=exc.message,
                terminal_id=terminal_id,
            )
            return
        raw_shell = envelope.get("shell")
        if raw_shell is not None and (
            not isinstance(raw_shell, str) or not SHELL_NAME_RE.fullmatch(raw_shell)
        ):
            payload = encode_terminal_started(
                terminal_id=terminal_id,
                shell="",
                cwd=str(scope.project_path),
                status="error",
                message="shell_unavailable",
            )
            await self._publish_terminal(chat_id, connection, payload)
            return
        bridge = self._terminal_bridge()
        session_key = webui_session_key(chat_id)
        result = await bridge.start(
            terminal_id=terminal_id,
            scope=scope,
            chat_id=chat_id,
            session_key=session_key,
            publisher=self._terminal_publisher(chat_id),
            shell=raw_shell if isinstance(raw_shell, str) else None,
        )
        payload = encode_terminal_started(
            terminal_id=terminal_id,
            shell=str(result.get("shell") or ""),
            cwd=str(result.get("cwd") or scope.project_path),
            status=result.get("status", "error"),
            message=result.get("message"),
            pty=bool(result.get("pty")),
        )
        await self._publish_terminal(chat_id, connection, payload)

    async def _handle_terminal_write(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        if connection not in self._webui_connections or not self._transport.is_allowed(client_id):
            await self._terminal_access_error(connection, "access_denied")
            return
        terminal_id = self._validate_terminal_id(envelope)
        if terminal_id is None:
            await self._terminal_access_error(connection, "invalid_terminal_id")
            return
        data = envelope.get("data")
        if (
            not isinstance(data, str)
            or not data
            or len(data) > _MAX_TERMINAL_WRITE_CHARS
        ):
            await self._terminal_access_error(
                connection, "invalid_terminal_data", terminal_id=terminal_id
            )
            return
        bridge = self._terminal_bridge_instance
        owner = bridge.owner_chat(terminal_id) if bridge is not None else None
        if owner is None:
            await self._terminal_access_error(
                connection, "unknown_terminal", terminal_id=terminal_id
            )
            return
        if owner not in self._transport.webui_connection_chats(connection):
            await self._terminal_access_error(
                connection, "terminal_not_attached", terminal_id=terminal_id
            )
            return
        error = await bridge.write(terminal_id=terminal_id, data=data)
        if error:
            await self._terminal_access_error(
                connection, error, terminal_id=terminal_id
            )

    async def _handle_terminal_resize(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        if connection not in self._webui_connections or not self._transport.is_allowed(client_id):
            await self._terminal_access_error(connection, "access_denied")
            return
        terminal_id = self._validate_terminal_id(envelope)
        if terminal_id is None:
            await self._terminal_access_error(connection, "invalid_terminal_id")
            return
        from threadkeep.webui.pty_terminal import MAX_PTY_COLS, MAX_PTY_ROWS

        cols, rows = envelope.get("cols"), envelope.get("rows")
        if (
            not isinstance(cols, int) or isinstance(cols, bool) or not 1 <= cols <= MAX_PTY_COLS
            or not isinstance(rows, int) or isinstance(rows, bool) or not 1 <= rows <= MAX_PTY_ROWS
        ):
            await self._terminal_access_error(
                connection, "invalid_terminal_resize", terminal_id=terminal_id
            )
            return
        bridge = self._terminal_bridge_instance
        owner = bridge.owner_chat(terminal_id) if bridge is not None else None
        if owner is None:
            await self._terminal_access_error(
                connection, "unknown_terminal", terminal_id=terminal_id
            )
            return
        if owner not in self._transport.webui_connection_chats(connection):
            await self._terminal_access_error(
                connection, "terminal_not_attached", terminal_id=terminal_id
            )
            return
        error = await bridge.resize(terminal_id=terminal_id, cols=cols, rows=rows)
        if error:
            await self._terminal_access_error(connection, error, terminal_id=terminal_id)

    async def _handle_terminal_kill(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        if connection not in self._webui_connections or not self._transport.is_allowed(client_id):
            await self._terminal_access_error(connection, "access_denied")
            return
        terminal_id = self._validate_terminal_id(envelope)
        if terminal_id is None:
            await self._terminal_access_error(connection, "invalid_terminal_id")
            return
        bridge = self._terminal_bridge_instance
        owner = bridge.owner_chat(terminal_id) if bridge is not None else None
        if owner is None and bridge is not None:
            owner = bridge.exited_owner(terminal_id)  # 60s grace: kill is idempotent
        if owner is None:
            await self._terminal_access_error(
                connection, "unknown_terminal", terminal_id=terminal_id
            )
            return
        if owner not in self._transport.webui_connection_chats(connection):
            await self._terminal_access_error(
                connection, "terminal_not_attached", terminal_id=terminal_id
            )
            return
        error = await bridge.kill(terminal_id=terminal_id)
        if error:
            await self._terminal_access_error(
                connection, error, terminal_id=terminal_id
            )

    async def _handle_terminal_list(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        if connection not in self._webui_connections or not self._transport.is_allowed(client_id):
            await self._terminal_access_error(connection, "access_denied")
            return
        bridge = self._terminal_bridge()
        terminals = bridge.list_visible(set(self._transport.webui_connection_chats(connection)))
        payload = encode_terminal_list_result(terminals)
        await self._transport.webui_send_event(
            connection,
            "terminal_list_result",
            **{key: value for key, value in payload.items() if key != "event"},
        )

    async def _handle_bind_writing_session(
        self,
        connection: ServerConnection,
        envelope: dict[str, Any],
    ) -> None:
        """文章 → 服务端会话绑定（契约 §1.2）：客户端只说文章 id。

        幂等：同一篇文章重复绑定返回同一 ``chat_id``；已存在会话时补齐 metadata。
        绑定会话的团队身份由服务端写入，首条消息到达前就已确定。
        """
        if connection not in self._webui_connections:
            await self._transport.webui_send_event(connection, "error", detail="access_denied")
            return
        article_id = envelope.get("article_id")
        if (
            not isinstance(article_id, str)
            or not article_id.strip()
            or len(article_id.strip()) > _MAX_ARTICLE_ID_CHARS
        ):
            await self._transport.webui_send_event(
                connection, "error", detail="invalid article_id"
            )
            return
        binder = self.gateway.writing_sessions
        if binder is None:
            await self._transport.webui_send_event(
                connection, "error", detail="writing_session_unavailable"
            )
            return
        try:
            bound = await asyncio.to_thread(binder.bind, article_id.strip())
        except ArticleNotFound:
            await self._transport.webui_send_event(
                connection, "error", detail="article not found"
            )
            return
        except Exception:  # noqa: BLE001 - 内部细节只进日志，客户端拿到稳定错误码
            logger.exception("writing session bind failed for article {}", article_id)
            await self._transport.webui_send_event(
                connection, "error", detail="writing_session_unavailable"
            )
            return
        try:
            scope = self._workspaces.scope_for_session_key(bound.session_key)
        except WorkspaceScopeError as exc:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="workspace_scope_rejected",
                reason=exc.message,
            )
            return
        self._transport.webui_attach(connection, bound.chat_id)
        await self._transport.webui_send_event(
            connection,
            "writing_session",
            **bound.to_dict(),
        )
        fields = self._session_projection.attach_fields(bound.session_key)
        await self._transport.webui_send_event(
            connection,
            "attached",
            chat_id=bound.chat_id,
            **fields,
        )
        await self._transport.webui_send_event(
            connection,
            "session_updated",
            chat_id=bound.chat_id,
            scope="metadata",
            workspace_scope=scope.payload(),
            team_binding=fields.get("team_binding"),
        )
        await self._transport.webui_hydrate(bound.chat_id)

    async def _handle_question_answer(
        self,
        connection: ServerConnection,
        envelope: dict[str, Any],
    ) -> None:
        """Resolve a pending ask_question future with the user's answer."""
        from threadkeep.agent.questions import resolve_answer

        question_id = envelope.get("question_id")
        answer = envelope.get("answer")
        if (
            not isinstance(question_id, str)
            or not question_id
            or not isinstance(answer, str)
            or not answer.strip()
            or len(answer) > 4000
        ):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="invalid_question_answer",
            )
            return
        if not resolve_answer(question_id, answer.strip()):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="unknown_question",
                chat_id=envelope.get("chat_id")
                if isinstance(envelope.get("chat_id"), str)
                else None,
            )

    async def _handle_set_reasoning_effort(
        self,
        connection: ServerConnection,
        envelope: dict[str, Any],
    ) -> None:
        chat_id = envelope.get("chat_id")
        raw_effort = envelope.get("reasoning_effort")
        sessions = self.gateway.session_manager
        if not is_valid_webui_chat_id(chat_id) or not isinstance(raw_effort, str) or sessions is None:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="invalid_reasoning_effort",
            )
            return
        effort = raw_effort.strip()
        session = sessions.get_or_create(webui_session_key(chat_id))
        if effort:
            try:
                allowed = self._reasoning_effort_options(session)
            except Exception:
                allowed = None
            if allowed is not None and effort not in allowed:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid_reasoning_effort",
                    chat_id=chat_id,
                )
                return
            session.metadata[SESSION_REASONING_EFFORT_METADATA_KEY] = effort
        else:
            session.metadata.pop(SESSION_REASONING_EFFORT_METADATA_KEY, None)
        sessions.save(session)
        await self._transport.send_session_updated(chat_id, scope="metadata")
        await self._transport.webui_send_event(
            connection,
            "session_updated",
            chat_id=chat_id,
            scope="metadata",
            reasoning_effort=effort,
        )

    def _reasoning_effort_options(self, session: Any) -> list[str]:
        from threadkeep.config.loader import load_config
        from threadkeep.session.model_selection import model_preset_from_metadata
        from threadkeep.webui.settings_models import reasoning_effort_values_for

        config = load_config(self.gateway.settings.config.path)
        try:
            preset_name = model_preset_from_metadata(session.metadata)
        except ValueError:
            preset_name = None
        try:
            preset = config.resolve_preset(preset_name)
        except KeyError:
            preset = config.resolve_preset(None)
        return reasoning_effort_values_for(preset.provider, preset.model)

    async def _validate_writing_context(
        self,
        chat_id: str,
        raw: Any,
        *,
        trusted: bool,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """校验发送帧里的 ``writing``：绑定、版本、团队成员与选区形状。

        返回 ``(metadata, error)``；任何一项不满足都拒绝整条消息。``revision``/``digest``
        用的是作者发请求前刷新的文章版本，库已经前进时按契约 §6 报版本冲突，绝不
        用旧版本覆盖新内容。
        """
        if not trusted:
            return None, "writing_article_unbound"
        binder = self.gateway.writing_sessions
        service = self.gateway.team_service
        if binder is None or service is None or not isinstance(raw, dict):
            return None, "writing_article_unbound"
        payload = cast(dict[str, Any], raw)
        article_id = payload.get("article_id")
        revision = payload.get("revision")
        digest = payload.get("digest")
        if not isinstance(article_id, str) or not article_id.strip():
            return None, "invalid_writing_context"
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            return None, "invalid_writing_context"
        if not isinstance(digest, str) or not digest.strip():
            return None, "invalid_writing_context"
        try:
            bound = await asyncio.to_thread(binder.resolve, article_id.strip())
        except ArticleNotFound:
            return None, "article not found"
        except Exception:  # noqa: BLE001 - 读不到绑定就当作未绑定
            logger.exception("writing session lookup failed for article {}", article_id)
            return None, "writing_article_unbound"
        if bound is None or bound.session_key != webui_session_key(chat_id):
            return None, "writing_article_unbound"
        if bound.article_revision != revision or bound.article_digest != digest:
            return None, (
                f"article_conflict current_revision={bound.article_revision}"
                f" article_id={bound.article_id}"
            )

        member_id = payload.get("member_id")
        if member_id not in (None, ""):
            if not isinstance(member_id, str):
                return None, "invalid_writing_context"
            try:
                detail = await asyncio.to_thread(
                    service.get_team_detail,
                    bound.team_id,
                    revision=bound.team_revision,
                )
            except Exception:  # noqa: BLE001 - 团队修订不可读 → 无法确认点名
                logger.exception(
                    "writing team roster lookup failed for team {} revision {}",
                    bound.team_id,
                    bound.team_revision,
                )
                return None, "writing_permission_denied"
            snapshot_raw = detail.get("snapshot")
            snapshot = (
                cast(dict[str, Any], snapshot_raw)
                if isinstance(snapshot_raw, dict)
                else {}
            )
            leader_raw = snapshot.get("leader")
            leader = (
                cast(dict[str, Any], leader_raw) if isinstance(leader_raw, dict) else {}
            )
            roster = {str(leader.get("id") or "")}
            members_raw = snapshot.get("members")
            for raw_entry in cast(list[Any], members_raw) if isinstance(members_raw, list) else []:
                entry = cast(dict[str, Any], raw_entry) if isinstance(raw_entry, dict) else None
                member_raw = entry.get("member") if entry is not None else None
                member = (
                    cast(dict[str, Any], member_raw)
                    if isinstance(member_raw, dict)
                    else None
                )
                if member is not None and isinstance(member.get("memberId"), str):
                    roster.add(member["memberId"])
            if member_id not in roster:
                return None, "writing_permission_denied"

        task = payload.get("task")
        if task not in (None, ""):
            if not isinstance(task, str) or task not in _WRITING_TASKS:
                return None, "invalid_writing_context"

        selection = payload.get("selection")
        normalized_selection: dict[str, Any] | None = None
        if selection is not None:
            if not isinstance(selection, dict):
                return None, "invalid_writing_context"
            selection_map = cast(dict[str, Any], selection)
            text = selection_map.get("text")
            start = selection_map.get("start")
            end = selection_map.get("end")
            if not isinstance(text, str) or not text:
                return None, "invalid_writing_context"
            if len(text) > _MAX_SELECTION_CHARS:
                return None, "invalid_writing_context"
            if (
                isinstance(start, bool)
                or not isinstance(start, int)
                or isinstance(end, bool)
                or not isinstance(end, int)
                or start < 0
                or end <= start
            ):
                return None, "invalid_writing_context"
            normalized_selection = {"text": text, "start": start, "end": end}
            for key in ("prefix", "suffix"):
                value = selection_map.get(key)
                if isinstance(value, str) and value:
                    if len(value) > _MAX_SELECTION_CONTEXT_CHARS:
                        return None, "invalid_writing_context"
                    normalized_selection[key] = value

        context: dict[str, Any] = {
            "article_id": bound.article_id,
            "revision": revision,
            "digest": digest,
        }
        if isinstance(member_id, str) and member_id:
            context["member_id"] = member_id
        if isinstance(task, str) and task:
            context["task"] = task
        if normalized_selection is not None:
            context["selection"] = normalized_selection
        return context, None

    async def _dispatch_message(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        chat_id = envelope.get("chat_id")
        content = envelope.get("content")
        if not is_valid_webui_chat_id(chat_id):
            await self._transport.webui_send_event(connection, "error", detail="invalid chat_id")
            return
        raw_turn_id = envelope.get("turn_id")
        turn_id = raw_turn_id if isinstance(raw_turn_id, str) and raw_turn_id else None
        rejection_fields = {
            "chat_id": chat_id,
            **({"turn_id": turn_id} if turn_id else {}),
        }
        if not self._transport.is_allowed(client_id):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="access_denied",
                **rejection_fields,
            )
            return
        if not isinstance(content, str):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="missing content",
                **rejection_fields,
            )
            return
        message_rejection = self._ingress.validate_text(content)
        if message_rejection is not None:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="message_rejected",
                reason=message_rejection,
                **rejection_fields,
            )
            return

        try:
            temporary_policy = self._temporary_chats.message_policy(
                connection,
                chat_id,
                content,
            )
        except TemporaryChatError as exc:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail=exc.detail,
                **rejection_fields,
            )
            return

        raw_media = envelope.get("media")
        media_paths: list[str] = []
        media_names: list[str | None] = []
        if raw_media is not None:
            if not isinstance(raw_media, list):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="attachment_rejected",
                    reason="malformed",
                    **rejection_fields,
                )
                return
            media_paths, reason = self._media.store_inbound_attachments(
                cast(list[Any], raw_media)
            )
            if reason is not None:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="attachment_rejected",
                    reason=reason,
                    **rejection_fields,
                )
                return
            for item in cast(list[Any], raw_media):
                attachment = cast(dict[str, Any], item) if isinstance(item, dict) else {}
                name = attachment.get("name")
                media_names.append((safe_filename(name) or None) if isinstance(name, str) else None)
            if temporary_policy is not None:
                self._temporary_chats.register_media(connection, chat_id, media_paths)

        if not content.strip() and not media_paths:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="missing content",
                **rejection_fields,
            )
            return
        self._transport.webui_attach(connection, chat_id)
        if temporary_policy is None or temporary_policy.hydrate_transcript:
            await self._transport.webui_hydrate(chat_id)

        scope = await self.workspace_scope_or_error(
            connection,
            lambda: (
                temporary_policy.workspace_scope
                if temporary_policy is not None
                else self._workspaces.scope_for_message(
                    envelope,
                    chat_id=chat_id,
                    chat_running=websocket_turn_wall_started_at(chat_id) is not None,
                    controls_available=self.workspace_controls_available(connection),
                )
            ),
            chat_id=chat_id,
            turn_id=turn_id,
        )
        if scope is None:
            return

        if not self._transport.is_allowed(client_id):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="access_denied",
                **rejection_fields,
            )
            return

        metadata: dict[str, Any] = {
            "remote": getattr(connection, "remote_address", None)
        }
        if envelope.get("webui") is True:
            metadata["webui"] = True
            metadata.update(self._transcripts.client_turn_metadata(envelope.get("turn_id")))
        trusted_webui = metadata.get("webui") is True and connection in self._webui_connections
        # Agent 选择只对完成过 WebUI 握手的连接开放：档案能决定本回合的提示词、
        # 工具与模型，不能由任意通道在 metadata 里随手指定。校验通过后由主循环
        # 消费同一个 id，前端展示的与真正执行的是同一份。
        if trusted_webui and envelope.get("agent") is not None:
            selected_agent, rejection = await asyncio.to_thread(
                normalize_agent_selection,
                envelope.get("agent"),
                scope.project_path,
            )
            if rejection is not None:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=rejection,
                    **rejection_fields,
                )
                return
            if selected_agent is not None:
                metadata[AGENT_PROFILE_METADATA_KEY] = selected_agent
        raw_writing = envelope.get("writing")
        if raw_writing is not None:
            writing_context, rejection = await self._validate_writing_context(
                chat_id, raw_writing, trusted=trusted_webui
            )
            if rejection is not None:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=rejection,
                    **rejection_fields,
                )
                return
            metadata[WRITING_CONTEXT_KEY] = writing_context
        is_user_shell = (
            trusted_webui
            and envelope.get("user_shell") is True
            and content.startswith("!")
        )
        if is_user_shell:
            metadata[INBOUND_META_USER_SHELL] = True
        dispatch_content = (
            f"{USER_SHELL_COMMAND} {content[1:].lstrip()}" if is_user_shell else content
        )
        cli_apps = normalize_cli_app_mentions(envelope.get("cli_apps"))
        if cli_apps:
            metadata["cli_apps"] = cli_apps
        mcp_presets = normalize_mcp_preset_mentions(
            envelope.get("mcp_presets"),
            config_path=self.gateway.settings.config.path,
        )
        if mcp_presets:
            metadata["mcp_presets"] = mcp_presets
        session_mentions: list[SessionMention] = []
        if trusted_webui and self._session_access is not None:
            session_mentions = await asyncio.to_thread(
                self._session_access.normalize_mentions,
                envelope.get("session_mentions"),
                exclude_session_key=webui_session_key(chat_id),
            )
            if session_mentions:
                metadata["session_mentions"] = session_mentions
        metadata[WORKSPACE_SCOPE_METADATA_KEY] = scope.metadata()
        # 团队绑定在发布这条消息之前取走：Leader 装配和会话落盘读同一份，「先普通回答、
        # 再变团队」就没有窗口（契约 §4）。取不到绑定的普通聊天照原样跑。
        # 只有完成过 WebUI 握手的连接才能取暂存：别的通道即便把 team_binding 塞进自己
        # 的 metadata 也没有服务端暂存可消费，注入面在这里就被关掉了。
        if trusted_webui:
            try:
                team_binding = await self._claim_team_binding(chat_id)
            except TeamBindingExpired as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=str(exc),
                    **rejection_fields,
                )
                return
            if team_binding is not None:
                metadata[SESSION_TEAM_BINDING_KEY] = team_binding.to_dict()
        is_webui = metadata.get("webui") is True
        queued_owner = None
        if is_webui and not is_user_shell and builtin_command_starts_agent_turn(content):
            # 登记用的 turn_id 必须和元数据里最终生效的那个一致：WebuiTurnRoutePolicy 靠
            # 这个相等关系确认「入站层已经为这条消息登记过 owner」。客户端没带 turn_id 时
            # 元数据里是上面补发的服务端 id，这里若仍传原始的 None，策略会另发一个**未登记**
            # 的 owner，turn_end 清它时找不到 → owner 永久残留，会话一直显示「回答中」，
            # 点停止只会得到 "No active task to stop."。
            registered_turn_id = metadata.get(WEBUI_TURN_METADATA_KEY)
            queued_owner = register_queued_websocket_turn_if_idle(
                chat_id,
                registered_turn_id if isinstance(registered_turn_id, str) else None,
            )
            if queued_owner is not None:
                metadata[WEBSOCKET_TURN_OWNER_METADATA_KEY] = queued_owner

        accepted = False
        try:
            if is_webui and (
                temporary_policy is None or temporary_policy.persist_transcript
            ):
                self._transcripts.append_user_message(
                    chat_id,
                    content,
                    metadata=metadata,
                    media_paths=media_paths or None,
                    cli_apps=cli_apps or None,
                    mcp_presets=mcp_presets or None,
                    session_mentions=session_mentions or None,
                )
            if trusted_webui:
                context_blocks: list[RuntimeContextBlock] = []
                quote = webui_quote_runtime_context(
                    {WEBUI_QUOTE_METADATA: envelope.get("quoted_context")}
                )
                if quote is not None:
                    context_blocks.append(quote)
                session_context = session_mentions_runtime_context(session_mentions)
                if session_context is not None:
                    context_blocks.append(session_context)
                if context_blocks:
                    metadata[RUNTIME_CONTEXT_INPUT_META] = context_blocks
            await self._transport.webui_dispatch_message(
                sender_id=client_id,
                chat_id=chat_id,
                content=dispatch_content,
                media=media_paths or None,
                metadata=metadata,
                is_dm=False,
                session_key=(
                    temporary_policy.session_key if temporary_policy is not None else None
                ),
                require_existing_session=(
                    temporary_policy.require_existing_session
                    if temporary_policy is not None
                    else False
                ),
            )
            self._workspaces.persist_scope(chat_id, scope)
            accepted = True
        finally:
            if not accepted and queued_owner is not None:
                clear_websocket_turn_if_current(chat_id, queued_owner)

        if is_webui:
            await self.broadcast_user_message(
                connection,
                chat_id,
                content,
                turn_id=turn_id,
                starts_turn=queued_owner is not None,
                media_paths=media_paths,
                media_names=media_names,
                cli_apps=cli_apps,
                mcp_presets=mcp_presets,
                session_mentions=session_mentions,
            )
        if is_webui and turn_id:
            active_turn_id = websocket_turn_id(chat_id)
            started_at = websocket_turn_wall_started_at(chat_id)
            await self._transport.webui_send_event(
                connection,
                "message_accepted",
                chat_id=chat_id,
                turn_id=turn_id,
                starts_turn=queued_owner is not None,
                **(
                    {"active_turn_id": active_turn_id}
                    if active_turn_id is not None
                    else {}
                ),
                **(
                    {"started_at": started_at}
                    if active_turn_id is not None and started_at is not None
                    else {}
                ),
            )

    async def start_webui_request(
        self,
        connection: ServerConnection,
        envelope: dict[str, Any],
    ) -> None:
        request_id = envelope.get("request_id")
        if not isinstance(request_id, str) or re.fullmatch(
            r"[A-Za-z0-9._:-]{1,128}",
            request_id,
        ) is None:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="invalid webui request_id",
            )
            return
        if connection not in self._webui_connections:
            await self.send_webui_response(
                connection,
                request_id,
                status=403,
                message="access_denied",
            )
            return

        action = envelope.get("action")
        payload = envelope.get("payload")
        if not is_webui_mutation_action(action):
            await self.send_webui_response(
                connection,
                request_id,
                status=400,
                message="invalid WebUI mutation action",
            )
            return
        if not isinstance(payload, dict):
            await self.send_webui_response(
                connection,
                request_id,
                status=400,
                message="WebUI mutation payload must be an object",
            )
            return

        payload_digest = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).digest()
        self.prune_request_operations()
        operation = self.request_operations.get(request_id)
        is_replay = operation is not None
        if operation is not None and (
            operation.action != action or operation.payload_digest != payload_digest
        ):
            await self.send_webui_response(
                connection,
                request_id,
                status=409,
                message="request_id was already used for a different WebUI mutation",
            )
            return
        if operation is None:
            # 上面 is_webui_mutation_action 已经把 action 收紧成 str。
            action_name = cast(str, action)
            operation_task = asyncio.create_task(
                self.execute_webui_request(
                    connection,
                    action_name,
                    cast(dict[str, Any], payload),
                )
            )
            new_operation = WebUIRequestOperation(
                action=action_name,
                payload_digest=payload_digest,
                task=operation_task,
            )
            operation = new_operation
            self.request_operations[request_id] = new_operation

            def mark_complete(_task: asyncio.Task[WebUIRequestResult]) -> None:
                current = self.request_operations.get(request_id)
                if current is not new_operation:
                    return
                new_operation.completed_at = time.monotonic()
                self.prune_request_operations()

            operation_task.add_done_callback(mark_complete)

        key = (connection, request_id)
        if key in self.request_tasks:
            return
        delivery_task = asyncio.create_task(
            self.deliver_webui_request(
                connection,
                request_id,
                operation.task,
                sequence=is_replay,
            )
        )
        self.request_tasks[key] = delivery_task

    def prune_request_operations(self) -> None:
        now = time.monotonic()
        for request_id, operation in tuple(self.request_operations.items()):
            if (
                operation.completed_at is not None
                and now - operation.completed_at >= _WEBUI_REQUEST_CACHE_TTL_S
            ):
                self.request_operations.pop(request_id, None)

        completed = sorted(
            (
                (operation.completed_at, request_id)
                for request_id, operation in self.request_operations.items()
                if operation.completed_at is not None
            ),
            key=lambda item: item[0],
        )
        for _, request_id in completed[:-_WEBUI_REQUEST_CACHE_MAX]:
            self.request_operations.pop(request_id, None)

    def discard_request_lock_if_idle(self, connection: ServerConnection) -> None:
        if connection in self._webui_connections:
            return
        if any(task_connection is connection for task_connection, _ in self.request_tasks):
            return
        self.request_locks.pop(connection, None)

    async def deliver_webui_request(
        self,
        connection: ServerConnection,
        request_id: str,
        operation_task: asyncio.Task[WebUIRequestResult],
        *,
        sequence: bool = False,
    ) -> None:
        try:
            if sequence:
                lock = self.request_locks.setdefault(connection, asyncio.Lock())
                async with lock:
                    result = await asyncio.shield(operation_task)
                    await self.send_webui_response(
                        connection,
                        request_id,
                        result=result.result,
                        status=result.status,
                        message=result.message,
                        code=result.code,
                    )
                return
            result = await asyncio.shield(operation_task)
            await self.send_webui_response(
                connection,
                request_id,
                result=result.result,
                status=result.status,
                message=result.message,
                code=result.code,
            )
        finally:
            self.request_tasks.pop((connection, request_id), None)
            self.discard_request_lock_if_idle(connection)

    async def execute_webui_request(
        self,
        connection: ServerConnection,
        action: str,
        payload: dict[str, Any],
    ) -> WebUIRequestResult:
        try:
            lock = self.request_locks.setdefault(connection, asyncio.Lock())
            async with lock:
                response = await self._http_router.dispatch_webui_mutation(
                    connection,
                    action,
                    payload,
                    # 会话身份由服务端从连接推导，绝不信 payload 里自称的 chatId。
                    caller_chats=self._transport.webui_connection_chats(connection),
                )
                status = response.status_code
                body = bytes(response.body).decode("utf-8", errors="replace").strip()
                if 200 <= status < 300:
                    try:
                        result = json.loads(body)
                    except json.JSONDecodeError:
                        return WebUIRequestResult(
                            status=502,
                            message="WebUI mutation returned an invalid response",
                        )
                    if action == "sidebar.update" and isinstance(result, dict):
                        await self.broadcast_webui_event(
                            "sidebar_state_updated",
                            state=result,
                        )
                    return WebUIRequestResult(result=result)
                try:
                    error_payload = json.loads(body)
                except json.JSONDecodeError:
                    error_payload = None
                error_code = (
                    error_payload.get("code")
                    if isinstance(error_payload, dict)
                    and isinstance(error_payload.get("code"), str)
                    else None
                )
                error_message = (
                    error_payload.get("error")
                    if isinstance(error_payload, dict)
                    and isinstance(error_payload.get("error"), str)
                    and error_payload["error"].strip()
                    else body or response.reason_phrase
                )
                return WebUIRequestResult(
                    status=status,
                    message=error_message,
                    code=error_code,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("WebUI mutation '{}' failed", action)
            return WebUIRequestResult(
                status=500,
                message="WebUI mutation failed",
            )

    async def send_webui_response(
        self,
        connection: ServerConnection,
        request_id: str,
        *,
        result: Any = None,
        status: int | None = None,
        message: str | None = None,
        code: str | None = None,
    ) -> None:
        if status is None:
            await self._transport.webui_send_event(
                connection,
                "webui_response",
                request_id=request_id,
                ok=True,
                result=result,
            )
            return
        await self._transport.webui_send_event(
            connection,
            "webui_response",
            request_id=request_id,
            ok=False,
            error={
                "status": status,
                "message": message or "WebUI mutation failed",
                **({"code": code} if code else {}),
            },
        )

    async def close(self) -> None:
        """Cancel command work and release application-owned gateway state."""
        if self._terminal_bridge_instance is not None:
            await self._terminal_bridge_instance.aclose()
            self._terminal_bridge_instance = None
        delivery_tasks = tuple(self.request_tasks.values())
        operation_tasks = tuple(operation.task for operation in self.request_operations.values())
        for task in (*delivery_tasks, *operation_tasks):
            task.cancel()
        if delivery_tasks:
            await asyncio.gather(*delivery_tasks, return_exceptions=True)
        if operation_tasks:
            await asyncio.gather(*operation_tasks, return_exceptions=True)
        self.request_tasks.clear()
        self.request_locks.clear()
        self.request_operations.clear()
        self.gateway.tokens.clear()
        self.gateway.endpoint.clear()
        self._temporary_chats.close()
