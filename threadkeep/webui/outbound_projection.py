"""Project agent runtime events onto the WebUI wire protocol."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, Callable, Protocol, TypeAlias

from loguru import logger

from threadkeep.agent.questions import pending_for_chat
from threadkeep.bus.events import OutboundMessage
from threadkeep.bus.outbound_events import (
    ContextCompactionEvent,
    GoalStateSyncEvent,
    GoalStatusEvent,
    ProgressEvent,
    QuestionRequestedEvent,
    RetryStatusEvent,
    RetryWaitEvent,
    RuntimeModelUpdatedEvent,
    SessionUpdatedEvent,
    TurnEndEvent,
    TurnModelUpdatedEvent,
    UserInputEvent,
    WritingEvent,
)
from threadkeep.session.webui_turns import clear_websocket_turn_if_current
from threadkeep.teams.events import TeamRunUpdateEvent
from threadkeep.webui.metadata import (
    WEBSOCKET_TURN_OWNER_METADATA_KEY,
    WEBUI_SYSTEM_COMMAND_TURN_PREFIX,
    WEBUI_TURN_METADATA_KEY,
)
from threadkeep.webui.outbound_wire import (
    SubagentExecutionWireEvent,
    TrajectoryBatchWireEvent,
    WebUIWirePayload,
    WebUIWirePersistence,
    encode_subagent_execution_event,
    encode_subagent_execution_snapshot,
    encode_team_snapshot,
    encode_trajectory_batch,
    encode_turn_end,
    project_notification,
)
from threadkeep.webui.session_identity import webui_session_key
from threadkeep.webui.session_projection import WebUISessionProjection

if TYPE_CHECKING:
    from websockets.asyncio.server import ServerConnection

# 重连时要补发的运行快照：调用方负责已经过白名单投影，返回的是 run 的 wire dict。
TeamHydrationProvider: TypeAlias = Callable[[str], Awaitable[list[dict[str, Any]]]]
SubagentHydrationProvider: TypeAlias = Callable[[str], Awaitable[dict[str, Any]]]


class WebUIOutboundTransport(Protocol):
    """Wire operations required by the outbound application projector."""

    def webui_subscribers(self, chat_id: str) -> tuple[ServerConnection, ...]: ...

    def webui_trajectory_subscribers(self, chat_id: str) -> tuple[ServerConnection, ...]: ...

    async def send_trajectory_payload(
        self,
        chat_id: str,
        payload: WebUIWirePayload,
    ) -> None: ...

    async def send_runtime_model_updated(
        self,
        *,
        model_name: str | None,
        model_preset: str | None = None,
    ) -> None: ...

    async def send_turn_model_updated(
        self,
        chat_id: str,
        *,
        model_name: str,
        model_preset: str | None = None,
        context_window_tokens: int | None = None,
        fallback: bool = False,
    ) -> None: ...

    async def send_user_input(
        self,
        chat_id: str,
        *,
        content: str,
        created_at_ms: int,
        provenance: dict[str, Any],
    ) -> None: ...

    async def send_payload(
        self,
        chat_id: str,
        payload: WebUIWirePayload,
        *,
        persistence: WebUIWirePersistence,
        metadata: dict[str, Any] | None = None,
        turn_owner: str | None = None,
    ) -> None: ...

    async def send_goal_state(self, chat_id: str, blob: dict[str, Any]) -> None: ...

    async def send_question_requested(
        self,
        chat_id: str,
        question: dict[str, Any],
    ) -> None: ...

    async def send_goal_status(
        self,
        chat_id: str,
        status: str,
        *,
        started_at: float | None = None,
        turn_id: str | None = None,
    ) -> None: ...

    async def send_session_updated(self, chat_id: str, *, scope: str | None = None) -> None: ...

    async def send_file_edit_events(
        self,
        chat_id: str,
        edits: list[dict[str, Any]],
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

    async def send_writing_event(
        self,
        chat_id: str,
        name: str,
        body: dict[str, Any],
    ) -> None:
        """Fan out one authored writing-collaboration frame (``event`` = *name*)."""
        ...

    async def send_projected_message(
        self,
        msg: OutboundMessage,
        progress_event: ProgressEvent | None,
    ) -> None: ...


class WebUIOutboundProjector:
    """Interpret runtime events without coupling that state machine to the channel."""

    def __init__(
        self,
        transport: WebUIOutboundTransport,
        session_projection: WebUISessionProjection,
        team_hydration: TeamHydrationProvider | None = None,
        subagent_hydration: SubagentHydrationProvider | None = None,
    ) -> None:
        self._transport = transport
        self._session_projection = session_projection
        # 团队快照来自 gateway 的那一份 TeamService：投影层不认识存储，只认已投影的 run。
        self._team_hydration = team_hydration
        self._subagent_hydration = subagent_hydration

    async def hydrate(self, chat_id: str) -> None:
        """Replay reconnect state through the existing stable wire operations."""
        for event in self._session_projection.hydration_events(
            webui_session_key(chat_id),
            chat_id,
        ):
            if event["event"] == "goal_state":
                await self._transport.send_goal_state(chat_id, event["goal_state"])
                continue
            await self._transport.send_goal_status(
                chat_id,
                "running",
                started_at=event["started_at"],
                turn_id=event.get("turn_id"),
            )
        for question in pending_for_chat(chat_id):
            await self._transport.send_question_requested(chat_id, question)
        if self._team_hydration is not None:
            for run in await self._team_hydration(chat_id):
                await self._transport.send_payload(
                    chat_id,
                    encode_team_snapshot(chat_id, run),
                    persistence="transient",
                )
        if self._subagent_hydration is not None:
            snapshot = await self._subagent_hydration(chat_id)
            await self._transport.send_payload(
                chat_id,
                encode_subagent_execution_snapshot(chat_id, snapshot),
                persistence="transient",
            )

    async def send(self, msg: OutboundMessage) -> None:
        event = msg.event
        if isinstance(event, RetryWaitEvent):
            return
        progress_event = event if isinstance(event, ProgressEvent) else None
        if isinstance(event, RuntimeModelUpdatedEvent):
            await self._transport.send_runtime_model_updated(
                model_name=event.model,
                model_preset=event.model_preset,
            )
            return

        if isinstance(event, WritingEvent):
            # 一个分支覆盖三种协作事件：帧名由 event_name 决定，载荷是已经白名单的 body
            # （契约 §5）。状态已落在写作库，重连靠 writing.collab.get 快照，不进 transcript。
            conns = list(self._transport.webui_subscribers(msg.chat_id))
            if conns:
                await self._transport.send_writing_event(msg.chat_id, event.event_name, event.body)
            return
        if isinstance(event, SubagentExecutionWireEvent):
            conns = list(self._transport.webui_subscribers(msg.chat_id))
            payload = encode_subagent_execution_event(msg.chat_id, event)
            if conns and payload is not None:
                await self._transport.send_payload(
                    msg.chat_id,
                    payload,
                    persistence="transient",
                )
            return
        if isinstance(event, TrajectoryBatchWireEvent):
            payload = encode_trajectory_batch(msg.chat_id, event.data)
            await self._transport.send_trajectory_payload(msg.chat_id, payload)
            return
        conns = list(self._transport.webui_subscribers(msg.chat_id))
        if not conns:
            quiet_events = (
                ProgressEvent,
                RetryStatusEvent,
                UserInputEvent,
                TurnEndEvent,
                SessionUpdatedEvent,
                GoalStatusEvent,
                GoalStateSyncEvent,
                QuestionRequestedEvent,
                ContextCompactionEvent,
                TeamRunUpdateEvent,
                WritingEvent,
                SubagentExecutionWireEvent,
            )
            log = (
                logger.debug
                if isinstance(event, quiet_events)
                else logger.warning
            )
            log("no active subscribers for chat_id={}", msg.chat_id)

        if isinstance(event, TurnModelUpdatedEvent):
            if conns:
                await self._transport.send_turn_model_updated(
                    msg.chat_id,
                    model_name=event.model,
                    model_preset=event.model_preset,
                    context_window_tokens=event.context_window_tokens,
                    fallback=event.fallback,
                )
            return
        if isinstance(event, UserInputEvent):
            if conns:
                await self._transport.send_user_input(
                    msg.chat_id,
                    content=event.content,
                    created_at_ms=event.created_at_ms,
                    provenance=event.provenance,
                )
            return
        notification = project_notification(msg.chat_id, event, msg.metadata)
        if notification is not None:
            if conns or notification.deliver_offline:
                kwargs: dict[str, Any] = (
                    {"metadata": msg.metadata} if notification.attach_turn_metadata else {}
                )
                await self._transport.send_payload(
                    msg.chat_id, notification.payload,
                    persistence=notification.persistence,
                    **kwargs,
                )
            return
        if isinstance(event, GoalStateSyncEvent):
            if conns:
                await self._transport.send_goal_state(
                    msg.chat_id,
                    event.goal_state or {"active": False},
                )
            return
        if isinstance(event, QuestionRequestedEvent):
            if conns:
                await self._transport.send_question_requested(msg.chat_id, event.question)
            return
        if isinstance(event, GoalStatusEvent):
            turn_id = (msg.metadata or {}).get(WEBUI_TURN_METADATA_KEY)
            current_turn_id = turn_id if isinstance(turn_id, str) else None
            turn_owner = (msg.metadata or {}).get(WEBSOCKET_TURN_OWNER_METADATA_KEY)
            current_turn_owner = turn_owner if isinstance(turn_owner, str) else None
            try:
                if conns and event.status in ("running", "idle"):
                    await self._transport.send_goal_status(
                        msg.chat_id,
                        event.status,
                        started_at=event.started_at,
                        turn_id=current_turn_id,
                    )
            finally:
                if event.status == "idle":
                    clear_websocket_turn_if_current(
                        msg.chat_id,
                        current_turn_owner,
                        preserve_persistence_failure=True,
                    )
            return
        if isinstance(event, TurnEndEvent):
            turn_id = (msg.metadata or {}).get(WEBUI_TURN_METADATA_KEY)
            session_update_scope = (
                "metadata"
                if isinstance(turn_id, str)
                and turn_id.startswith(WEBUI_SYSTEM_COMMAND_TURN_PREFIX)
                else "thread"
            )
            turn_owner = (msg.metadata or {}).get(WEBSOCKET_TURN_OWNER_METADATA_KEY)
            await self._transport.send_payload(
                msg.chat_id,
                encode_turn_end(msg.chat_id, event, msg.metadata),
                persistence="turn_complete",
                metadata=msg.metadata,
                turn_owner=turn_owner if isinstance(turn_owner, str) else None,
            )
            await self._transport.send_session_updated(msg.chat_id, scope=session_update_scope)
            return
        if isinstance(event, SessionUpdatedEvent):
            if conns:
                await self._transport.send_session_updated(msg.chat_id, scope=event.scope)
            return
        if progress_event and progress_event.file_edit_events:
            await self._transport.send_file_edit_events(
                msg.chat_id,
                progress_event.file_edit_events,
                msg.metadata,
            )
            return
        await self._transport.send_projected_message(msg, progress_event)
