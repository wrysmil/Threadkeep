import { decodeNotification } from "../../../packages/client-events/notifications";
import type {
  ConnectionStatus,
  InboundEvent,
  NewChatTeam,
  Outbound,
  OutboundCliAppMention,
  OutboundMcpPresetMention,
  OutboundMedia,
  SessionMention,
  SidebarStatePayload,
  GoalStateWsPayload,
  TeamBinding,
  TerminalEvent,
  WorkspaceScopePayload,
  WritingChangedEvent,
  WritingSendContext,
  WritingSessionInfo,
} from "./types";
import { createHostWebSocket } from "./runtime";

/** WebSocket readyState constants, referenced by value to stay portable
 * across runtimes that don't expose a global ``WebSocket`` (tests, SSR). */
const WS_OPEN = 1;
const WS_CLOSING = 2;
const HOST_SOCKET_URL_PREFIX = "threadkeep-host://";

function createDefaultSocket(url: string): WebSocket {
  if (url.startsWith(HOST_SOCKET_URL_PREFIX)) {
    return createHostWebSocket(url);
  }
  return new WebSocket(url);
}

/** Inbound WebSocket ``console.log`` / parse-failure ``console.warn``.
 *
 * - **Dev** (non-production bundle): **on by default** — messages appear at default log level.
 * - **Production**: off unless ``localStorage.setItem('threadkeep_debug_ws','1')`` (or ``true``).
 * - **Silence anywhere**: ``localStorage.setItem('threadkeep_debug_ws','0')`` (or ``false`` / ``off``).
 * Values are read on every frame; no reload needed.
 */
function wsInboundDebugEnabled(): boolean {
  if (typeof globalThis === "undefined") return false;
  try {
    if (import.meta.env.MODE === "test") return false;
    const ls = (globalThis as unknown as { localStorage?: Storage }).localStorage;
    const raw = ls?.getItem("threadkeep_debug_ws")?.trim().toLowerCase() ?? "";
    if (raw === "0" || raw === "false" || raw === "off" || raw === "no") {
      return false;
    }
    if (raw === "1" || raw === "true" || raw === "on" || raw === "yes") {
      return true;
    }
    return !import.meta.env.PROD;
  } catch {
    return !import.meta.env.PROD;
  }
}

/** Shorten streaming text fields so logging stays usable for huge deltas. */
function summarizeInboundWsPayload(ev: InboundEvent): unknown {
  const kind = (ev as { event?: string }).event;
  if (kind !== "delta" && kind !== "reasoning_delta") return ev;
  const row = { ...(ev as object) } as Record<string, unknown>;
  const text = typeof row.text === "string" ? row.text : "";
  const max = 240;
  if (text.length > max) {
    row.text = `${text.slice(0, max)}… (${text.length} chars)`;
  }
  return row;
}

type Unsubscribe = () => void;
type EventHandler = (ev: InboundEvent) => void;

export interface TrajectoryBatchFrame {
  event: "trajectory_batch";
  type: "trajectory_batch";
  chat_id: string;
  session_id: string;
  from_seq: number;
  to_seq: number;
  durable_seq: number;
  history_generation: number;
  events: unknown[];
  record_updates: unknown[];
}
type StatusHandler = (status: ConnectionStatus) => void;
type RuntimeModelHandler = (modelName: string | null, modelPreset?: string | null) => void;
type SessionUpdateScope = "metadata" | "thread" | string;
type SessionUpdateHandler = (
  chatId: string,
  scope?: SessionUpdateScope,
  workspaceScope?: WorkspaceScopePayload,
  reasoningEffort?: string | null,
) => void;
type SidebarStateUpdateHandler = (state: SidebarStatePayload) => void;
type RunStatusHandler = (chatId: string, startedAt: number | null) => void;

/** Structured errors surfaced to the UI.
 *
 * Most entries are transport-level or protocol-level faults. Runtime and
 * workspace failures are promoted here when they must remain visible outside
 * the message stream.
 */
export type StreamError =
  /** Server rejected the inbound frame as too large (WS close code 1009).
   * This is the transport fallback after text and attachment policies have
   * already been checked independently. */
  | { kind: "message_too_big"; chatId?: string; turnId?: string }
  | {
      kind: "workspace_scope_rejected";
      reason?: string;
      chatId?: string;
      turnId?: string;
    }
  | {
      kind: "turn_rejected";
      detail?: string;
      reason?: string;
      chatId: string;
      turnId: string;
    }
  | {
      kind: "model_request_failed";
      chatId: string;
      turnId?: string;
      errorKind?: string;
      attempts?: number;
    };

type ErrorHandler = (error: StreamError) => void;

interface PendingRequest<T> {
  resolve: (value: T) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
}

interface PendingWebUIRequest extends PendingRequest<unknown> {
  serializedFrame: string;
}

export class WebUIMutationError extends Error {
  status: number;
  code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
    this.name = "WebUIMutationError";
  }
}

interface PendingChatRequest extends PendingRequest<string> {
  temporary: boolean;
}

const SYSTEM_COMMAND_TURN_PREFIX = "webui-system:";
const TURN_REJECTION_DETAILS = new Set([
  "access_denied",
  "attachment_rejected",
  "message_rejected",
  "missing content",
  "workspace_scope_rejected",
]);

/** Contract §1.2 terminal events. Mirrors the four host→client event names. */
const TERMINAL_EVENT_NAMES = new Set([
  "terminal_started",
  "terminal_output",
  "terminal_snapshot",
  "terminal_exit",
  "terminal_list_result",
]);

/** Mirrors backend ``_TERMINAL_ID_RE`` (inbound_commands.py §1.1). */
const TERMINAL_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;
/** Mirrors backend ``_MAX_TERMINAL_WRITE_CHARS`` (contract §1.1: data 1..64000). */
const MAX_TERMINAL_WRITE_CHARS = 64_000;

function isTerminalFrameTarget(
  value: InboundEvent,
): boolean {
  const event = (value as { event?: string }).event;
  if (typeof event !== "string") return false;
  if (TERMINAL_EVENT_NAMES.has(event)) return true;
  if (event !== "error") return false;
  return typeof (value as { terminal_id?: unknown }).terminal_id === "string";
}

export function isSystemCommandTurnId(value: string | null | undefined): value is string {
  return typeof value === "string" && value.startsWith(SYSTEM_COMMAND_TURN_PREFIX);
}

export interface ThreadkeepClientOptions {
  url: string;
  reconnect?: boolean;
  /** Maximum UTF-8 bytes accepted for one websocket message. */
  maxFrameBytes?: number;
  /** Called when a connection drops so the app can refresh its token. */
  onReauth?: () => Promise<string | null>;
  /** Inject a custom WebSocket factory (used by unit tests). */
  socketFactory?: (url: string) => WebSocket;
  /** Delay-cap for reconnect backoff (ms). */
  maxBackoffMs?: number;
}

export interface CanonicalRunSnapshot {
  /** User turn ids present in the canonical transcript page. */
  observedTurnIds: readonly string[];
  /** Whether the server still considers the transcript tail active. */
  hasPendingToolCalls: boolean;
  /** Exact active turn when supplied by a current gateway. */
  activeTurnId?: string | null;
}

type PendingMessageState = "queued" | "sent" | "unknown" | "accepted";

interface PendingMessageSend {
  chatId: string;
  turnId: string;
  startsNewRun: boolean;
  state: PendingMessageState;
}

/**
 * Singleton WebSocket client that multiplexes chat streams.
 *
 * One socket carries many chat_ids: the server tags every outbound event with
 * ``chat_id``, and this class fans those events out to handlers registered
 * per chat. Reconnects are transparent and re-attach every known chat_id.
 */
export class ThreadkeepClient {
  private socket: WebSocket | null = null;
  private statusHandlers = new Set<StatusHandler>();
  private runtimeModelHandlers = new Set<RuntimeModelHandler>();
  private sessionUpdateHandlers = new Set<SessionUpdateHandler>();
  private sidebarStateUpdateHandlers = new Set<SidebarStateUpdateHandler>();
  private runStatusHandlers = new Set<RunStatusHandler>();
  private errorHandlers = new Set<ErrorHandler>();
  private terminalEventHandlers = new Set<(event: TerminalEvent) => void>();
  // chat_id -> handlers listening on it
  private chatHandlers = new Map<string, Set<EventHandler>>();
  private trajectoryHandlers = new Map<string, Set<(batch: TrajectoryBatchFrame) => void>>();
  private trajectorySubscriptions = new Map<string, number>();
  /** Inbound frames received while no subscriber is registered (e.g. user switched away). */
  private pendingInboundByChat = new Map<string, InboundEvent[]>();
  private static readonly PENDING_INBOUND_MAX = 2000;
  // chat_ids we've attached to since connect; re-attached after reconnects
  private knownChats = new Set<string>();
  /** Temporary chats are connection-owned and intentionally not reattached. */
  private temporaryChatIds = new Set<string>();
  /** Wall-clock run strip: updated from ``goal_status`` even with no ``onChat`` subscriber. */
  private runStartedAtByChatId = new Map<string, number>();
  /** Per-turn clocks let a rejected newer turn fall back without borrowing its timer. */
  private runStartedAtByTurnKey = new Map<string, number>();
  /** Monotonic per-chat generation for local sends and observed backend runs. */
  private runGenerationByChatId = new Map<string, number>();
  /** Turn associated with the latest generation, retained after idle for reconciliation. */
  private latestRunTurnIdByChatId = new Map<string, string>();
  /** Submitted or running turns not yet closed by lifecycle or canonical state. */
  private unsettledRunTurnIdsByChatId = new Map<string, Set<string>>();
  /** Correlated WebUI sends retained until protocol/canonical disposition. */
  private pendingMessageSends = new Map<string, PendingMessageSend>();
  /** Message sends written to the current socket but not yet acknowledged. */
  private socketPendingMessageSendKeys = new Set<string>();
  /** Last application frame written, used only for conservative 1009 attribution. */
  private lastSocketMessageSendKey: string | null = null;
  /** Canonically completed turns whose delayed websocket frames must be ignored. */
  private canonicalCompletedTurnIdsByChatId = new Map<string, Set<string>>();
  private static readonly COMPLETED_TURN_FENCE_MAX = 256;
  /** Latest ``goal_state`` snapshot per ``chat_id`` (multi-session isolation). */
  private goalStateByChatId = new Map<string, GoalStateWsPayload>();
  /** Server-confirmed team binding per ``chat_id``; the client never invents one. */
  private teamBindingByChatId = new Map<string, TeamBinding | null>();
  private pendingNewChat: PendingChatRequest | null = null;
  private pendingTranscriptions = new Map<string, PendingRequest<string>>();
  private pendingSystemCommands = new Map<string, PendingRequest<void>>();
  private pendingWebUIRequests = new Map<string, PendingWebUIRequest>();
  /** Article ids this connection has bound; re-bound after every reconnect. */
  private writingArticles = new Set<string>();
  private pendingWritingBindings = new Map<string, PendingRequest<WritingSessionInfo>>();
  private writingBindingPromises = new Map<string, Promise<WritingSessionInfo>>();
  private writingChangedHandlers = new Set<(ev: WritingChangedEvent) => void>();
  // Frames queued while the socket is not yet OPEN
  private sendQueue: Outbound[] = [];
  private reconnectAttempts = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private readonly shouldReconnect: boolean;
  private readonly maxBackoffMs: number;
  private maxFrameBytes: number | undefined;
  private socketFactory: (url: string) => WebSocket;
  private currentUrl: string;
  private status_: ConnectionStatus = "idle";
  private readyChatId: string | null = null;
  // Set by ``close()`` so the onclose handler knows the drop was intentional
  // and must not schedule a reconnect or flip status back to "reconnecting".
  private intentionallyClosed = false;

  constructor(private options: ThreadkeepClientOptions) {
    this.shouldReconnect = options.reconnect ?? true;
    this.maxBackoffMs = options.maxBackoffMs ?? 15_000;
    this.maxFrameBytes = this.normalizeMaxFrameBytes(options.maxFrameBytes);
    this.socketFactory = options.socketFactory ?? createDefaultSocket;
    this.currentUrl = options.url;
  }

  get status(): ConnectionStatus {
    return this.status_;
  }

  get defaultChatId(): string | null {
    return this.readyChatId;
  }

  /** Swap the URL (e.g. after fetching a fresh token) then reconnect. */
  updateUrl(url: string, socketFactory?: (url: string) => WebSocket): void {
    this.currentUrl = url;
    if (socketFactory) {
      this.socketFactory = socketFactory;
    }
  }

  onStatus(handler: StatusHandler): Unsubscribe {
    this.statusHandlers.add(handler);
    handler(this.status_);
    return () => {
      this.statusHandlers.delete(handler);
    };
  }

  onRuntimeModelUpdate(handler: RuntimeModelHandler): Unsubscribe {
    this.runtimeModelHandlers.add(handler);
    return () => {
      this.runtimeModelHandlers.delete(handler);
    };
  }

  onSessionUpdate(handler: SessionUpdateHandler): Unsubscribe {
    this.sessionUpdateHandlers.add(handler);
    return () => {
      this.sessionUpdateHandlers.delete(handler);
    };
  }

  onSidebarStateUpdate(handler: SidebarStateUpdateHandler): Unsubscribe {
    this.sidebarStateUpdateHandlers.add(handler);
    return () => {
      this.sidebarStateUpdateHandlers.delete(handler);
    };
  }

  onRunStatus(handler: RunStatusHandler): Unsubscribe {
    this.runStatusHandlers.add(handler);
    for (const [chatId, startedAt] of this.runStartedAtByChatId) {
      handler(chatId, startedAt);
    }
    return () => {
      this.runStatusHandlers.delete(handler);
    };
  }

  /** Subscribe to transport-level faults (see :type:`StreamError`). */
  onError(handler: ErrorHandler): Unsubscribe {
    this.errorHandlers.add(handler);
    return () => {
      this.errorHandlers.delete(handler);
    };
  }

  /** Subscribe to terminal-channel events (contract §1.2). Connection-scoped:
   * terminal frames carry no ``chat_id`` and bypass the per-chat pipeline. */
  onTerminalEvent(handler: (event: TerminalEvent) => void): Unsubscribe {
    this.terminalEventHandlers.add(handler);
    return () => {
      this.terminalEventHandlers.delete(handler);
    };
  }

  /** Last ``goal_status`` ``started_at`` (unix sec) for *chatId*, if the turn is running. */
  getRunStartedAt(chatId: string): number | null {
    const v = this.runStartedAtByChatId.get(chatId);
    return v === undefined ? null : v;
  }

  /** Canonical lifecycle turn currently owning the run for *chatId*, if known. */
  getRunTurnId(chatId: string): string | null {
    return this.latestRunTurnIdByChatId.get(chatId) ?? null;
  }

  /** Clear the optimistic run state immediately after the user stops a turn. */
  finishRunLocally(chatId: string): void {
    const unsettled = [...(this.unsettledRunTurnIdsByChatId.get(chatId) ?? [])];
    for (const turnId of unsettled) this.settleRunTurn(chatId, turnId);
    this.latestRunTurnIdByChatId.delete(chatId);
    if (this.runStartedAtByChatId.delete(chatId)) {
      this.emitRunStatus(chatId, null);
    }
  }

  /** Refresh transport policy after bootstrap token renewal. */
  updateMaxFrameBytes(maxFrameBytes?: number): void {
    this.maxFrameBytes = this.normalizeMaxFrameBytes(maxFrameBytes);
  }

  /** Generation captured when an HTTP thread reconciliation starts. */
  getRunGeneration(chatId: string): number {
    return this.runGenerationByChatId.get(chatId) ?? 0;
  }

  /** Whether a locally submitted lifecycle turn still lacks a terminal disposition. */
  hasUnsettledRun(chatId: string): boolean {
    return (this.unsettledRunTurnIdsByChatId.get(chatId)?.size ?? 0) > 0;
  }

  private normalizeMaxFrameBytes(value: number | undefined): number | undefined {
    if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
      return undefined;
    }
    return Math.floor(value);
  }

  private canonicalTurnWillSettle(
    chatId: string,
    turnId: string,
    completed: ReadonlySet<string>,
    observed: ReadonlySet<string>,
    snapshot?: CanonicalRunSnapshot,
  ): boolean {
    if (completed.has(turnId)) return true;
    if (!snapshot || snapshot.activeTurnId === turnId) return false;
    if (snapshot.hasPendingToolCalls) return false;
    if (observed.has(turnId)) return true;
    const pending = this.pendingMessageSends.get(this.runSendKey(chatId, turnId));
    return pending?.state === "unknown" || pending?.state === "accepted";
  }

  private settleNonLifecycleCanonicalSends(
    chatId: string,
    completed: ReadonlySet<string>,
    observed: ReadonlySet<string>,
    snapshot?: CanonicalRunSnapshot,
  ): void {
    for (const pending of [...this.pendingMessageSends.values()]) {
      if (pending.chatId !== chatId || pending.startsNewRun) continue;
      if (!this.canonicalTurnWillSettle(
        chatId,
        pending.turnId,
        completed,
        observed,
        snapshot,
      )) continue;
      this.clearPendingMessageSend(chatId, pending.turnId);
    }
  }

  private prunePendingInboundTurn(chatId: string, turnId: string): void {
    const pending = this.pendingInboundByChat.get(chatId);
    if (!pending) return;
    const remaining = pending.filter((event) => (
      !("turn_id" in event)
      || event.turn_id !== turnId
    ));
    if (remaining.length > 0) this.pendingInboundByChat.set(chatId, remaining);
    else this.pendingInboundByChat.delete(chatId);
  }

  /**
   * Pure preflight for canonical reconciliation.
   *
   * Unlike ``reconcileCanonicalCompletion``, this does not add completion
   * fences, prune queued frames, settle turns, or emit run-status updates.
   */
  canReconcileCanonicalCompletion(
    chatId: string,
    expectedRunGeneration: number,
    completedTurnIds: readonly string[],
    snapshot?: CanonicalRunSnapshot,
  ): boolean {
    const completed = new Set(this.canonicalCompletedTurnIdsByChatId.get(chatId));
    for (const turnId of completedTurnIds) {
      if (turnId) completed.add(turnId);
    }
    const observed = new Set(
      snapshot?.observedTurnIds.filter((turnId) => turnId.length > 0) ?? [],
    );
    const willSettle = (turnId: string): boolean => this.canonicalTurnWillSettle(
      chatId,
      turnId,
      completed,
      observed,
      snapshot,
    );
    const latestRunTurnId = this.latestRunTurnIdByChatId.get(chatId);
    const latestRunIsRepresented = (
      typeof latestRunTurnId === "string"
      && (
        completed.has(latestRunTurnId)
        || (
          observed.has(latestRunTurnId)
          && willSettle(latestRunTurnId)
        )
      )
    );
    const unsettledTurnIds = this.unsettledRunTurnIdsByChatId.get(chatId);
    const hasUnrepresentedTurn = (
      unsettledTurnIds !== undefined
      && Array.from(unsettledTurnIds).some((turnId) => !willSettle(turnId))
    );
    const hasUnidentifiedActiveRun = (
      this.runStartedAtByChatId.has(chatId)
      && latestRunTurnId === undefined
      && (snapshot === undefined || snapshot.hasPendingToolCalls)
    );
    if (hasUnrepresentedTurn || hasUnidentifiedActiveRun) return false;
    return (
      this.getRunGeneration(chatId) === expectedRunGeneration
      || latestRunIsRepresented
    );
  }

  /**
   * Atomically accept an HTTP snapshot as completed if no unrepresented run
   * started while the request was in flight.
   *
   * Completed turn ids are fenced even when the snapshot loses the generation
   * race: delayed websocket frames for older turns must never mutate newer UI.
   */
  reconcileCanonicalCompletion(
    chatId: string,
    expectedRunGeneration: number,
    completedTurnIds: readonly string[],
    snapshot?: CanonicalRunSnapshot,
  ): boolean {
    const fences = this.canonicalCompletedTurnIdsByChatId.get(chatId) ?? new Set<string>();
    for (const turnId of completedTurnIds) {
      if (!turnId) continue;
      fences.add(turnId);
    }
    while (fences.size > ThreadkeepClient.COMPLETED_TURN_FENCE_MAX) {
      const oldest = fences.values().next().value;
      if (typeof oldest !== "string") break;
      fences.delete(oldest);
    }
    if (fences.size > 0) this.canonicalCompletedTurnIdsByChatId.set(chatId, fences);
    const pendingInbound = this.pendingInboundByChat.get(chatId);
    if (pendingInbound) {
      const remaining = pendingInbound.filter((event) => {
        const turnId = "turn_id" in event && typeof event.turn_id === "string"
          ? event.turn_id
          : null;
        return turnId === null || !fences.has(turnId);
      });
      if (remaining.length > 0) this.pendingInboundByChat.set(chatId, remaining);
      else this.pendingInboundByChat.delete(chatId);
    }

    if (!this.canReconcileCanonicalCompletion(
      chatId,
      expectedRunGeneration,
      [],
      snapshot,
    )) {
      return false;
    }

    const completed = new Set(fences);
    const observed = new Set(
      snapshot?.observedTurnIds.filter((turnId) => turnId.length > 0) ?? [],
    );
    const unsettledTurnIds = this.unsettledRunTurnIdsByChatId.get(chatId);
    if (unsettledTurnIds) {
      for (const turnId of [...unsettledTurnIds]) {
        if (!this.canonicalTurnWillSettle(
          chatId,
          turnId,
          completed,
          observed,
          snapshot,
        )) continue;
        unsettledTurnIds.delete(turnId);
        this.clearPendingMessageSend(chatId, turnId);
        this.runStartedAtByTurnKey.delete(this.runSendKey(chatId, turnId));
      }
      if (unsettledTurnIds.size === 0) this.unsettledRunTurnIdsByChatId.delete(chatId);
    }
    this.settleNonLifecycleCanonicalSends(chatId, completed, observed, snapshot);
    if (this.runStartedAtByChatId.delete(chatId)) {
      this.emitRunStatus(chatId, null);
    }
    return true;
  }

  /** Last ``goal_state`` payload for *chatId*, if any frame has arrived this connection. */
  getGoalState(chatId: string): GoalStateWsPayload | undefined {
    return this.goalStateByChatId.get(chatId);
  }

  private advanceRunGeneration(chatId: string, turnId?: string): void {
    this.runGenerationByChatId.set(chatId, this.getRunGeneration(chatId) + 1);
    if (turnId) {
      this.latestRunTurnIdByChatId.set(chatId, turnId);
      const unsettled = this.unsettledRunTurnIdsByChatId.get(chatId) ?? new Set<string>();
      unsettled.add(turnId);
      this.unsettledRunTurnIdsByChatId.set(chatId, unsettled);
    } else {
      this.latestRunTurnIdByChatId.delete(chatId);
    }
  }

  private settleRunTurn(chatId: string, turnId?: string): void {
    if (!turnId) return;
    this.clearPendingMessageSend(chatId, turnId);
    this.runStartedAtByTurnKey.delete(this.runSendKey(chatId, turnId));
    const unsettled = this.unsettledRunTurnIdsByChatId.get(chatId);
    if (!unsettled) return;
    unsettled.delete(turnId);
    if (unsettled.size === 0) this.unsettledRunTurnIdsByChatId.delete(chatId);
  }

  private runSendKey(chatId: string, turnId: string): string {
    return `${chatId}\u0000${turnId}`;
  }

  private trackPendingMessageSend(
    chatId: string,
    turnId: string,
    startsNewRun: boolean,
  ): void {
    const key = this.runSendKey(chatId, turnId);
    this.pendingMessageSends.set(key, {
      chatId,
      turnId,
      startsNewRun,
      state: "queued",
    });
  }

  private clearPendingMessageSend(chatId: string, turnId: string): void {
    const key = this.runSendKey(chatId, turnId);
    this.pendingMessageSends.delete(key);
    this.socketPendingMessageSendKeys.delete(key);
    this.sendQueue = this.sendQueue.filter((frame) => !(
      frame.type === "message"
      && frame.chat_id === chatId
      && frame.turn_id === turnId
    ));
  }

  private recordRunAcceptance(chatId: string, turnId?: string): void {
    if (!turnId) return;
    const key = this.runSendKey(chatId, turnId);
    const pending = this.pendingMessageSends.get(key);
    if (!pending) return;
    this.socketPendingMessageSendKeys.delete(key);
    if (!pending.startsNewRun) {
      this.pendingMessageSends.delete(key);
      return;
    }
    pending.state = "accepted";
  }

  private recordCanonicalTurnOwnership(
    ev: Extract<InboundEvent, { event: "message_accepted" | "user_message" }>,
  ): void {
    const activeTurnId = ev.active_turn_id;
    if (!activeTurnId) return;

    // Two clients can optimistically submit while the chat still looks idle.
    // The gateway admits exactly one owner and classifies the other message as
    // steering. Replace the local guess before its ACK can preserve the wrong
    // run identity.
    if (ev.turn_id && ev.turn_id !== activeTurnId) {
      const pending = this.pendingMessageSends.get(this.runSendKey(ev.chat_id, ev.turn_id));
      if (pending?.startsNewRun) this.settleRunTurn(ev.chat_id, ev.turn_id);
    }
    if (this.latestRunTurnIdByChatId.get(ev.chat_id) !== activeTurnId) {
      this.advanceRunGeneration(ev.chat_id, activeTurnId);
    }
    if (typeof ev.started_at === "number") {
      this.runStartedAtByTurnKey.set(
        this.runSendKey(ev.chat_id, activeTurnId),
        ev.started_at,
      );
      const previous = this.runStartedAtByChatId.get(ev.chat_id);
      this.runStartedAtByChatId.set(ev.chat_id, ev.started_at);
      if (previous !== ev.started_at) this.emitRunStatus(ev.chat_id, ev.started_at);
    }
  }

  private recordRunRejection(chatId: string, turnId?: string): void {
    if (!turnId) return;
    const rejectedLatest = this.latestRunTurnIdByChatId.get(chatId) === turnId;
    this.settleRunTurn(chatId, turnId);
    this.prunePendingInboundTurn(chatId, turnId);
    if (!rejectedLatest) return;

    const unsettled = this.unsettledRunTurnIdsByChatId.get(chatId);
    const previousTurnId = unsettled ? Array.from(unsettled).at(-1) : undefined;
    if (previousTurnId) {
      this.latestRunTurnIdByChatId.set(chatId, previousTurnId);
      const previousStartedAt = this.runStartedAtByTurnKey.get(
        this.runSendKey(chatId, previousTurnId),
      );
      const currentStartedAt = this.runStartedAtByChatId.get(chatId);
      if (previousStartedAt === undefined) {
        if (this.runStartedAtByChatId.delete(chatId)) {
          this.emitRunStatus(chatId, null);
        }
      } else {
        this.runStartedAtByChatId.set(chatId, previousStartedAt);
        if (currentStartedAt !== previousStartedAt) {
          this.emitRunStatus(chatId, previousStartedAt);
        }
      }
      return;
    }
    this.latestRunTurnIdByChatId.delete(chatId);
    if (this.runStartedAtByChatId.delete(chatId)) {
      this.emitRunStatus(chatId, null);
    }
  }

  private legacyRejectionTarget(ev: Extract<InboundEvent, { event: "error" }>): {
    chatId: string;
    turnId: string;
  } | null {
    if (!ev.detail || !TURN_REJECTION_DETAILS.has(ev.detail)) return null;
    if (
      ev.detail === "workspace_scope_rejected"
      && ev.chat_id === undefined
      && this.pendingNewChat
    ) return null;
    const candidates = [...this.pendingMessageSends.values()].filter((pending) => (
      // A legacy error can only reject a frame currently awaiting its first
      // server disposition. Accepted or prior-connection unknown sends are
      // not safe candidates for an uncorrelated frame.
      pending.state === "sent"
      && (ev.chat_id === undefined || pending.chatId === ev.chat_id)
    ));
    if (candidates.length !== 1) return null;
    const [candidate] = candidates;
    if (
      this.lastSocketMessageSendKey
      !== this.runSendKey(candidate.chatId, candidate.turnId)
    ) return null;
    return { chatId: candidate.chatId, turnId: candidate.turnId };
  }

  private uniqueUnsettledTurnId(chatId: string): string | null {
    const unsettled = this.unsettledRunTurnIdsByChatId.get(chatId);
    if (!unsettled || unsettled.size !== 1) return null;
    return unsettled.values().next().value ?? null;
  }

  private isCanonicalCompletedTurnEvent(chatId: string, ev: InboundEvent): boolean {
    const turnId = "turn_id" in ev && typeof ev.turn_id === "string" ? ev.turn_id : null;
    return (
      turnId !== null
      && this.canonicalCompletedTurnIdsByChatId.get(chatId)?.has(turnId) === true
    );
  }

  private isSupersededRunCompletion(chatId: string, ev: InboundEvent): boolean {
    if (
      ev.event !== "turn_end"
      && !(ev.event === "goal_status" && ev.status === "idle")
    ) {
      return false;
    }
    const turnId = "turn_id" in ev && typeof ev.turn_id === "string" ? ev.turn_id : undefined;
    const latestRunTurnId = this.latestRunTurnIdByChatId.get(chatId);
    if (turnId === undefined && latestRunTurnId !== undefined) return true;
    return (
      turnId !== undefined
      && latestRunTurnId !== undefined
      && turnId !== latestRunTurnId
    );
  }

  private recordRunCompletion(chatId: string, turnId?: string): void {
    this.settleRunTurn(chatId, turnId);
    const latestRunTurnId = this.latestRunTurnIdByChatId.get(chatId);
    const closesCurrentRun = latestRunTurnId === undefined || turnId === latestRunTurnId;
    if (closesCurrentRun && this.runStartedAtByChatId.delete(chatId)) {
      this.emitRunStatus(chatId, null);
    }
  }

  private recordGoalStatusForRunStrip(chatId: string, ev: InboundEvent): void {
    if (ev.event === "turn_end") {
      this.recordRunCompletion(chatId, ev.turn_id);
      return;
    }
    if (ev.event !== "goal_status") return;
    if (ev.status === "running" && typeof ev.started_at === "number") {
      this.advanceRunGeneration(chatId, ev.turn_id);
      if (ev.turn_id) {
        this.runStartedAtByTurnKey.set(
          this.runSendKey(chatId, ev.turn_id),
          ev.started_at,
        );
      }
      const previous = this.runStartedAtByChatId.get(chatId);
      this.runStartedAtByChatId.set(chatId, ev.started_at);
      if (previous !== ev.started_at) this.emitRunStatus(chatId, ev.started_at);
    } else {
      this.recordRunCompletion(chatId, ev.turn_id);
    }
  }

  private recordGoalStateSnapshot(chatId: string, ev: InboundEvent): void {
    if (ev.event === "goal_state") {
      this.goalStateByChatId.set(chatId, ev.goal_state);
      return;
    }
    if (ev.event === "turn_end" && ev.goal_state != null && typeof ev.goal_state === "object") {
      this.goalStateByChatId.set(chatId, ev.goal_state);
    }
  }

  /** Subscribe to events for a given chat_id. Auto-attaches on the next open. */
  onChat(chatId: string, handler: EventHandler): Unsubscribe {
    let handlers = this.chatHandlers.get(chatId);
    if (!handlers) {
      handlers = new Set();
      this.chatHandlers.set(chatId, handlers);
    }
    handlers.add(handler);
    const pending = this.pendingInboundByChat.get(chatId);
    if (pending !== undefined && pending.length > 0) {
      const flushed = pending.splice(0);
      this.pendingInboundByChat.delete(chatId);
      for (const ev of flushed) {
        handler(ev);
      }
    }
    this.attach(chatId);
    return () => {
      const current = this.chatHandlers.get(chatId);
      if (!current) return;
      current.delete(handler);
      if (current.size === 0) this.chatHandlers.delete(chatId);
    };
  }

  connect(): void {
    if (this.socket && this.socket.readyState < WS_CLOSING) return;
    this.intentionallyClosed = false;
    this.setStatus("connecting");
    const sock = this.socketFactory(this.currentUrl);
    this.socket = sock;
    sock.onopen = () => this.handleOpen();
    sock.onmessage = (ev) => this.handleMessage(ev);
    sock.onerror = () => this.setStatus("error");
    sock.onclose = (ev) => this.handleClose(ev);
  }

  close(): void {
    this.intentionallyClosed = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    const sock = this.socket;
    this.socket = null;
    try {
      sock?.close();
    } catch {
      // ignore
    }
    this.clearTemporaryChats();
    this.setStatus("closed");
  }

  discardTemporaryChat(chatId: string): void {
    if (!this.temporaryChatIds.has(chatId)) return;
    if (this.socket?.readyState === WS_OPEN) {
      this.rawSend({ type: "discard_temporary_chat", chat_id: chatId });
    }
    this.forgetTemporaryChat(chatId);
  }

  /** Ask the server to provision a new chat_id; resolves with the assigned id.
   *
   * ``team`` only states the local choice for a brand-new chat; the confirmed
   * binding is whatever the server sends back as ``team_binding``.
   */
  newChat(
    timeoutMs: number = 5_000,
    workspaceScope?: WorkspaceScopePayload | null,
    team?: NewChatTeam | null,
  ): Promise<string> {
    if (this.pendingNewChat) {
      return Promise.reject(new Error("newChat already in flight"));
    }
    return new Promise<string>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingNewChat = null;
        reject(new Error("newChat timed out"));
      }, timeoutMs);
      this.pendingNewChat = { resolve, reject, timer, temporary: false };
      this.queueSend({
        type: "new_chat",
        ...(workspaceScope ? { workspace_scope: workspaceScope } : {}),
        ...(team
          ? {
              team_id: team.teamId,
              ...(team.teamRevision ? { team_revision: team.teamRevision } : {}),
            }
          : {}),
      });
    });
  }

  /** Server-confirmed team binding for a chat; null means an ordinary chat. */
  teamBindingFor(chatId: string): TeamBinding | null {
    return this.teamBindingByChatId.get(chatId) ?? null;
  }

  /** Ask the WebUI gateway to create a connection-owned non-persistent chat. */
  newTemporaryChat(timeoutMs: number = 5_000): Promise<string> {
    if (this.pendingNewChat) {
      return Promise.reject(new Error("newChat already in flight"));
    }
    return new Promise<string>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingNewChat = null;
        reject(new Error("newTemporaryChat timed out"));
      }, timeoutMs);
      this.pendingNewChat = { resolve, reject, timer, temporary: true };
      this.queueSend({ type: "new_temporary_chat" });
    });
  }

  transcribeAudio(
    dataUrl: string,
    options?: { durationMs?: number; timeoutMs?: number },
  ): Promise<string> {
    const requestId = crypto.randomUUID();
    const timeoutMs = options?.timeoutMs ?? 120_000;
    return new Promise<string>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingTranscriptions.delete(requestId);
        reject(new Error("transcription timed out"));
      }, timeoutMs);
      this.pendingTranscriptions.set(requestId, { resolve, reject, timer });
      this.queueSend({
        type: "transcribe_audio",
        request_id: requestId,
        data_url: dataUrl,
        ...(options?.durationMs !== undefined ? { duration_ms: options.durationMs } : {}),
      });
    });
  }

  /**
   * Send one WebUI mutation over the authenticated socket. Pending requests are
   * replayed with the same request_id after reconnect so the gateway can join or
   * replay the original operation. A client-side timeout still ends all retries.
   */
  requestMutation<T>(
    action: string,
    payload: Record<string, unknown> = {},
    timeoutMs: number = 20_000,
  ): Promise<T> {
    const socket = this.socket;
    if (!socket || socket.readyState !== WS_OPEN) {
      return Promise.reject(
        new WebUIMutationError(503, "WebUI connection is not open"),
      );
    }
    const requestId = crypto.randomUUID();
    const frame: Outbound = {
      type: "webui_request",
      request_id: requestId,
      action,
      payload,
    };
    if (!this.frameFitsTransport(frame)) {
      return Promise.reject(
        new WebUIMutationError(413, "WebUI mutation payload is too large"),
      );
    }

    return new Promise<T>((resolve, reject) => {
      let serializedFrame: string;
      try {
        serializedFrame = JSON.stringify(frame);
      } catch {
        reject(new WebUIMutationError(503, "Could not encode WebUI request"));
        return;
      }
      const timer = setTimeout(() => {
        this.pendingWebUIRequests.delete(requestId);
        reject(
          new WebUIMutationError(
            504,
            `WebUI request timed out after ${timeoutMs}ms`,
          ),
        );
      }, timeoutMs);
      this.pendingWebUIRequests.set(requestId, {
        resolve: (value) => resolve(value as T),
        reject,
        timer,
        serializedFrame,
      });
      try {
        socket.send(serializedFrame);
      } catch {
        clearTimeout(timer);
        this.pendingWebUIRequests.delete(requestId);
        reject(new WebUIMutationError(503, "Could not send WebUI request"));
      }
    });
  }

  /** Ask the server to create a non-destructive fork before a user-message index. */
  forkChat(
    sourceChatId: string,
    beforeUserIndex: number,
    title?: string,
    timeoutMs: number = 5_000,
  ): Promise<string> {
    if (this.pendingNewChat) {
      return Promise.reject(new Error("newChat already in flight"));
    }
    return new Promise<string>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingNewChat = null;
        reject(new Error("forkChat timed out"));
      }, timeoutMs);
      this.pendingNewChat = { resolve, reject, timer, temporary: false };
      this.queueSend({
        type: "fork_chat",
        source_chat_id: sourceChatId,
        before_user_index: beforeUserIndex,
        ...(title?.trim() ? { title: title.trim() } : {}),
      });
    });
  }

  /**
   * Bind this connection to an article's creative-team session. The server owns
   * the chat id and team identity; repeated calls are idempotent and the
   * binding is re-established automatically after a reconnect.
   */
  bindWritingSession(articleId: string, timeoutMs: number = 10_000): Promise<WritingSessionInfo> {
    const inFlight = this.writingBindingPromises.get(articleId);
    if (inFlight) return inFlight;
    this.writingArticles.add(articleId);
    const promise = new Promise<WritingSessionInfo>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingWritingBindings.delete(articleId);
        this.writingBindingPromises.delete(articleId);
        reject(new Error("bindWritingSession timed out"));
      }, timeoutMs);
      this.pendingWritingBindings.set(articleId, {
        resolve: (value) => {
          this.writingBindingPromises.delete(articleId);
          resolve(value);
        },
        reject: (error) => {
          this.writingBindingPromises.delete(articleId);
          reject(error);
        },
        timer,
      });
      this.queueSend({ type: "bind_writing_session", article_id: articleId });
    });
    this.writingBindingPromises.set(articleId, promise);
    return promise;
  }

  /** Stop re-binding an article (e.g. its editor unmounted). */
  unbindWritingSession(articleId: string): void {
    this.writingArticles.delete(articleId);
    const pending = this.pendingWritingBindings.get(articleId);
    if (!pending) return;
    clearTimeout(pending.timer);
    this.pendingWritingBindings.delete(articleId);
    this.writingBindingPromises.delete(articleId);
    pending.reject(new Error("bindWritingSession cancelled"));
  }

  /** Article-scoped changes committed by writing tools (not chat stream events). */
  onWritingChanged(handler: (ev: WritingChangedEvent) => void): Unsubscribe {
    this.writingChangedHandlers.add(handler);
    return () => {
      this.writingChangedHandlers.delete(handler);
    };
  }

  attach(chatId: string): void {
    if (this.temporaryChatIds.has(chatId)) return;
    this.knownChats.add(chatId);
    if (this.socket?.readyState === WS_OPEN) {
      this.queueSend({ type: "attach", chat_id: chatId });
    }
  }

  /** Subscribe this connection to committed trajectory batches for one chat. */
  subscribeTrajectory(chatId: string, afterSeq: number): void {
    this.trajectorySubscriptions.set(chatId, Math.max(0, afterSeq));
    this.queueSend({
      type: "trajectory_subscribe",
      chat_id: chatId,
      after_seq: Math.max(0, afterSeq),
    });
  }

  unsubscribeTrajectory(chatId: string): void {
    if (!this.trajectorySubscriptions.delete(chatId)) return;
    this.queueSend({ type: "trajectory_unsubscribe", chat_id: chatId });
  }

  /** Advance the reconnect cursor only after the client actually applied a batch. */
  updateTrajectoryCursor(chatId: string, seq: number): void {
    const current = this.trajectorySubscriptions.get(chatId);
    if (current === undefined || seq <= current) return;
    this.trajectorySubscriptions.set(chatId, seq);
  }

  onTrajectoryBatch(
    chatId: string,
    handler: (batch: TrajectoryBatchFrame) => void,
  ): Unsubscribe {
    let handlers = this.trajectoryHandlers.get(chatId);
    if (!handlers) {
      handlers = new Set();
      this.trajectoryHandlers.set(chatId, handlers);
    }
    handlers.add(handler);
    return () => {
      const current = this.trajectoryHandlers.get(chatId);
      if (!current) return;
      current.delete(handler);
      if (current.size === 0) this.trajectoryHandlers.delete(chatId);
    };
  }

  sendMessage(
    chatId: string,
    content: string,
    media?: OutboundMedia[],
    options?: {
      cliApps?: OutboundCliAppMention[];
      mcpPresets?: OutboundMcpPresetMention[];
      sessionMentions?: SessionMention[];
      /** Agent profile id that takes over this turn (``@agent``). */
      agentId?: string;
      quotedContext?: string;
      workspaceScope?: WorkspaceScopePayload | null;
      turnId?: string;
      writing?: WritingSendContext;
      /** False for side-channel or injected messages that do not own a lifecycle. */
      startsNewRun?: boolean;
    },
  ): void {
    const temporary = this.temporaryChatIds.has(chatId);
    if (!temporary) this.knownChats.add(chatId);
    const frame: Outbound = {
      type: "message",
      chat_id: chatId,
      content,
      ...(media && media.length > 0 ? { media } : {}),
      ...(options?.cliApps?.length ? { cli_apps: options.cliApps } : {}),
      ...(options?.mcpPresets?.length ? { mcp_presets: options.mcpPresets } : {}),
      ...(options?.sessionMentions?.length
        ? { session_mentions: options.sessionMentions }
        : {}),
      ...(options?.agentId ? { agent: options.agentId } : {}),
      ...(options?.quotedContext?.trim() ? { quoted_context: options.quotedContext.trim() } : {}),
      ...(options?.workspaceScope ? { workspace_scope: options.workspaceScope } : {}),
      ...(options?.turnId ? { turn_id: options.turnId } : {}),
      ...(options?.writing ? { writing: options.writing } : {}),
      webui: true,
    };
    if (!this.frameFitsTransport(frame)) {
      if (options?.turnId && isSystemCommandTurnId(options.turnId)) {
        this.rejectSystemCommand(options.turnId, "message_too_big");
      }
      this.emitError({
        kind: "message_too_big",
        chatId,
        ...(options?.turnId ? { turnId: options.turnId } : {}),
      });
      return;
    }
    if (options?.turnId && !isSystemCommandTurnId(options.turnId)) {
      const startsNewRun = options.startsNewRun !== false;
      if (startsNewRun) this.advanceRunGeneration(chatId, options.turnId);
      this.trackPendingMessageSend(chatId, options.turnId, startsNewRun);
    }
    this.queueSend(frame);
  }

  sendSystemCommand(chatId: string, command: string, timeoutMs = 5_000): Promise<void> {
    const normalized = command.trim();
    const turnId = `${SYSTEM_COMMAND_TURN_PREFIX}${crypto.randomUUID()}`;
    return new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingSystemCommands.delete(turnId);
        reject(new Error("system command timed out"));
      }, timeoutMs);
      this.pendingSystemCommands.set(turnId, { resolve, reject, timer });
      this.sendMessage(chatId, normalized, undefined, { turnId });
    });
  }

  setWorkspaceScope(chatId: string, workspaceScope: WorkspaceScopePayload): void {
    if (this.temporaryChatIds.has(chatId)) return;
    this.knownChats.add(chatId);
    this.queueSend({
      type: "set_workspace_scope",
      chat_id: chatId,
      workspace_scope: workspaceScope,
    });
  }

  // -- terminal channel (contract 2026-10-11 §1.1) --------------------------

  /** Open (or idempotently re-request) one terminal. ``sessionKey`` omitted
   * lets the server resolve the connection's default / single attached chat.
   * ``shell`` (contract v2) is a whitelisted short name (e.g. ``"zsh"``);
   * omitted/``null`` keeps the platform default. */
  terminalStart(
    terminalId: string,
    sessionKey?: string | null,
    shell?: string | null,
  ): void {
    if (!TERMINAL_ID_PATTERN.test(terminalId)) return;
    this.queueSend({
      type: "terminal_start",
      terminal_id: terminalId,
      ...(sessionKey ? { session_key: sessionKey } : {}),
      ...(shell ? { shell } : {}),
    });
  }

  /** Submit one input segment; the server accumulates lines and never echoes. */
  terminalWrite(terminalId: string, data: string): void {
    if (
      !TERMINAL_ID_PATTERN.test(terminalId)
      || data.length < 1
      || data.length > MAX_TERMINAL_WRITE_CHARS
    ) {
      return;
    }
    this.queueSend({ type: "terminal_write", terminal_id: terminalId, data });
  }

  /** Contract v2: push the xterm geometry to a PTY terminal. Guarded against
   * non-integer / out-of-bounds values (backend caps: cols<=500, rows<=200). */
  terminalResize(terminalId: string, cols: number, rows: number): void {
    if (!TERMINAL_ID_PATTERN.test(terminalId)) return;
    if (!Number.isInteger(cols) || cols < 1 || cols > 500) return;
    if (!Number.isInteger(rows) || rows < 1 || rows > 200) return;
    this.queueSend({ type: "terminal_resize", terminal_id: terminalId, cols, rows });
  }

  terminalKill(terminalId: string): void {
    if (!TERMINAL_ID_PATTERN.test(terminalId)) return;
    this.queueSend({ type: "terminal_kill", terminal_id: terminalId });
  }

  terminalList(): void {
    this.queueSend({ type: "terminal_list" });
  }

  answerQuestion(chatId: string, questionId: string, answer: string): void {
    this.knownChats.add(chatId);
    this.queueSend({
      type: "question_answer",
      chat_id: chatId,
      question_id: questionId,
      answer,
    });
  }

  setReasoningEffort(chatId: string, reasoningEffort: string): void {
    if (this.temporaryChatIds.has(chatId)) return;
    this.knownChats.add(chatId);
    this.queueSend({
      type: "set_reasoning_effort",
      chat_id: chatId,
      reasoning_effort: reasoningEffort,
    });
  }

  setSidebarState(state: SidebarStatePayload): Promise<SidebarStatePayload> {
    return this.requestMutation<SidebarStatePayload>("sidebar.update", { state });
  }

  // -- internals ---------------------------------------------------------

  private setStatus(status: ConnectionStatus): void {
    if (this.status_ === status) return;
    this.status_ = status;
    for (const handler of this.statusHandlers) handler(status);
  }

  private clearRunStatusesForReconnect(): void {
    if (this.runStartedAtByChatId.size === 0) return;
    const chatIds = [...this.runStartedAtByChatId.keys()];
    this.runStartedAtByChatId.clear();
    this.runStartedAtByTurnKey.clear();
    for (const chatId of chatIds) this.emitRunStatus(chatId, null);
  }

  private handleOpen(): void {
    this.setStatus("open");
    this.reconnectAttempts = 0;
    // Re-attach every known chat_id so deliveries continue routing after a drop.
    for (const chatId of this.knownChats) {
      this.rawSend({ type: "attach", chat_id: chatId });
    }
    for (const [chatId, afterSeq] of this.trajectorySubscriptions) {
      this.rawSend({
        type: "trajectory_subscribe",
        chat_id: chatId,
        after_seq: afterSeq,
      });
    }
    // The article binding is connection-scoped on the server; restore it before
    // any queued message with writing metadata is flushed.
    for (const articleId of this.writingArticles) {
      this.rawSend({ type: "bind_writing_session", article_id: articleId });
    }
    for (const pending of this.pendingWebUIRequests.values()) {
      this.rawSendSerialized(pending.serializedFrame);
    }
    // Flush anything queued during reconnect.
    const queued = this.sendQueue.splice(0);
    for (const frame of queued) this.rawSend(frame);
  }

  private handleMessage(ev: MessageEvent): void {
    let parsed: InboundEvent;
    try {
      parsed = JSON.parse(typeof ev.data === "string" ? ev.data : "") as InboundEvent;
      if (decodeNotification(parsed) === null) return;
    } catch {
      if (wsInboundDebugEnabled()) {
        const raw = typeof ev.data === "string" ? ev.data : String(ev.data);
        console.warn(
          "[threadkeep ws inbound] invalid JSON",
          raw.length > 400 ? `${raw.slice(0, 400)}… (${raw.length} chars)` : raw,
        );
      }
      return;
    }

    if (wsInboundDebugEnabled()) {
      console.log("[threadkeep ws inbound]", summarizeInboundWsPayload(parsed));
    }

    // Terminal frames are connection-scoped (no chat_id): route the four
    // contract events and terminal-scoped error frames to terminal
    // subscribers before the chat pipeline sees them.
    if (isTerminalFrameTarget(parsed)) {
      for (const handler of [...this.terminalEventHandlers]) {
        handler(parsed as unknown as TerminalEvent);
      }
      return;
    }

    if (parsed.event === "writing_session") {
      const pending = this.pendingWritingBindings.get(parsed.article_id);
      if (!pending) return;
      clearTimeout(pending.timer);
      this.pendingWritingBindings.delete(parsed.article_id);
      pending.resolve(parsed);
      return;
    }

    if (parsed.event === "writing_changed") {
      for (const handler of [...this.writingChangedHandlers]) handler(parsed);
      return;
    }

    if (parsed.event === "webui_response") {
      const pending = this.pendingWebUIRequests.get(parsed.request_id);
      if (!pending) return;
      clearTimeout(pending.timer);
      this.pendingWebUIRequests.delete(parsed.request_id);
      if (parsed.ok) {
        pending.resolve(parsed.result);
      } else {
        const status = Number.isFinite(parsed.error?.status)
          ? parsed.error.status
          : 500;
        const message = parsed.error?.message || "WebUI mutation failed";
        const code = typeof parsed.error?.code === "string"
          ? parsed.error.code
          : undefined;
        pending.reject(new WebUIMutationError(status, message, code));
      }
      return;
    }

    if (parsed.event === "error" && !parsed.turn_id) {
      const fallback = this.legacyRejectionTarget(parsed);
      if (fallback) {
        parsed = {
          ...parsed,
          chat_id: parsed.chat_id ?? fallback.chatId,
          turn_id: fallback.turnId,
        };
      }
    }
    // A bind failure is the only uncorrelated error frame that can arrive while
    // a writing session request is pending.
    if (
      parsed.event === "error"
      && !parsed.chat_id
      && !parsed.turn_id
      && this.pendingWritingBindings.size > 0
    ) {
      const detail = parsed.detail || "writing_session_unavailable";
      const reason = parsed.reason ? `:${parsed.reason}` : "";
      for (const pending of this.pendingWritingBindings.values()) {
        clearTimeout(pending.timer);
        pending.reject(new Error(`${detail}${reason}`));
      }
      this.pendingWritingBindings.clear();
      this.writingBindingPromises.clear();
      return;
    }
    if (
      (parsed.event === "goal_status" || parsed.event === "turn_end")
      && !parsed.turn_id
    ) {
      const fallbackTurnId = this.uniqueUnsettledTurnId(parsed.chat_id);
      if (fallbackTurnId) parsed = { ...parsed, turn_id: fallbackTurnId };
    }

    const turnId = "turn_id" in parsed && typeof parsed.turn_id === "string"
      ? parsed.turn_id
      : null;
    if ((parsed as { event?: string }).event === "trajectory_batch") {
      const batch = parsed as unknown as TrajectoryBatchFrame;
      const handlers = this.trajectoryHandlers.get(batch.chat_id);
      if (handlers) {
        for (const handler of [...handlers]) handler(batch);
      }
      return;
    }
    if (parsed.event === "message_accepted" || parsed.event === "user_message") {
      this.recordCanonicalTurnOwnership(parsed);
    }
    if (parsed.event === "message_accepted") {
      this.recordRunAcceptance(parsed.chat_id, parsed.turn_id);
      if (!isSystemCommandTurnId(turnId)) {
        this.dispatch(parsed.chat_id, parsed);
      }
      return;
    }
    if (isSystemCommandTurnId(turnId)) {
      if (parsed.event === "error") {
        this.rejectSystemCommand(
          turnId,
          [parsed.detail, parsed.reason].filter(Boolean).join(":") || "server error",
        );
      } else if (parsed.event === "message" || parsed.event === "turn_end") {
        this.resolveSystemCommand(turnId);
      }
      return;
    }

    const correlatedChatId = (parsed as { chat_id?: string }).chat_id;
    if (parsed.event === "error" && correlatedChatId && turnId) {
      this.recordRunRejection(correlatedChatId, turnId);
      if (parsed.detail !== "workspace_scope_rejected") {
        this.emitError({
          kind: "turn_rejected",
          detail: parsed.detail,
          reason: parsed.reason,
          chatId: correlatedChatId,
          turnId,
        });
      }
    } else if (parsed.event !== "error" && correlatedChatId && turnId) {
      // Lifecycle traffic is also an implicit acceptance signal for clients
      // connected to an older gateway that doesn't emit message_accepted.
      this.recordRunAcceptance(correlatedChatId, turnId);
    }

    if (parsed.event === "ready") {
      this.readyChatId = parsed.chat_id;
      this.knownChats.add(parsed.chat_id);
      return;
    }

    if (parsed.event === "attached") {
      if (parsed.temporary === true) {
        this.temporaryChatIds.add(parsed.chat_id);
      } else {
        this.knownChats.add(parsed.chat_id);
      }
      if (parsed.team_binding !== undefined) {
        this.teamBindingByChatId.set(parsed.chat_id, parsed.team_binding ?? null);
      }
      if (
        this.pendingNewChat
        && this.pendingNewChat.temporary === (parsed.temporary === true)
      ) {
        clearTimeout(this.pendingNewChat.timer);
        this.pendingNewChat.resolve(parsed.chat_id);
        this.pendingNewChat = null;
      }
      this.dispatch(parsed.chat_id, parsed);
      return;
    }

    if (parsed.event === "runtime_model_updated") {
      this.emitRuntimeModelUpdate(parsed.model_name || null, parsed.model_preset ?? null);
      return;
    }

    if (parsed.event === "transcription_result") {
      this.resolveTranscription(parsed.request_id, parsed.text);
      return;
    }

    if (parsed.event === "transcription_error") {
      this.rejectTranscription(parsed.request_id, parsed.detail || "error");
      return;
    }

    if (parsed.event === "session_updated") {
      if (parsed.team_binding !== undefined) {
        this.teamBindingByChatId.set(parsed.chat_id, parsed.team_binding ?? null);
      }
      this.emitSessionUpdate(
        parsed.chat_id,
        parsed.scope,
        parsed.workspace_scope,
        parsed.reasoning_effort,
      );
      return;
    }

    if (parsed.event === "sidebar_state_updated") {
      this.emitSidebarStateUpdate(parsed.state);
      return;
    }

    if (parsed.event === "error" && parsed.detail === "workspace_scope_rejected") {
      this.emitError({
        kind: "workspace_scope_rejected",
        reason: parsed.reason,
        chatId: parsed.chat_id,
        turnId: parsed.turn_id,
      });
      if (this.pendingNewChat) {
        clearTimeout(this.pendingNewChat.timer);
        this.pendingNewChat.reject(new Error(`workspace_scope_rejected:${parsed.reason || ""}`));
        this.pendingNewChat = null;
      }
    }

    if (parsed.event === "error" && this.pendingNewChat) {
      clearTimeout(this.pendingNewChat.timer);
      const detail = typeof parsed.detail === "string" ? parsed.detail : "server error";
      const reason = typeof parsed.reason === "string" && parsed.reason ? `:${parsed.reason}` : "";
      this.pendingNewChat.reject(new Error(`${detail}${reason}`));
      this.pendingNewChat = null;
    }

    const chatId = (parsed as { chat_id?: string }).chat_id;
    if (chatId) {
      if (this.isCanonicalCompletedTurnEvent(chatId, parsed)) return;
      const supersededRunCompletion = this.isSupersededRunCompletion(chatId, parsed);
      this.recordGoalStatusForRunStrip(chatId, parsed);
      if (supersededRunCompletion) return;
      this.recordGoalStateSnapshot(chatId, parsed);
      this.dispatch(chatId, parsed);
    }
  }

  private emitRuntimeModelUpdate(modelName: string | null, modelPreset?: string | null): void {
    for (const handler of this.runtimeModelHandlers) {
      handler(modelName, modelPreset);
    }
  }

  private emitSessionUpdate(
    chatId: string,
    scope?: SessionUpdateScope,
    workspaceScope?: WorkspaceScopePayload,
    reasoningEffort?: string | null,
  ): void {
    for (const handler of this.sessionUpdateHandlers) {
      handler(chatId, scope, workspaceScope, reasoningEffort);
    }
  }

  private emitSidebarStateUpdate(state: SidebarStatePayload): void {
    for (const handler of this.sidebarStateUpdateHandlers) {
      handler(state);
    }
  }

  private emitRunStatus(chatId: string, startedAt: number | null): void {
    for (const handler of this.runStatusHandlers) {
      handler(chatId, startedAt);
    }
  }

  private dispatch(chatId: string, ev: InboundEvent): void {
    const handlers = this.chatHandlers.get(chatId);
    if (handlers !== undefined && handlers.size > 0) {
      for (const h of handlers) {
        h(ev);
      }
      return;
    }
    let q = this.pendingInboundByChat.get(chatId);
    if (!q) {
      q = [];
      this.pendingInboundByChat.set(chatId, q);
    }
    q.push(ev);
    const over = q.length - ThreadkeepClient.PENDING_INBOUND_MAX;
    if (over > 0) {
      q.splice(0, over);
    }
  }

  private handleClose(event?: { code?: number }): void {
    this.socket = null;
    this.clearTemporaryChats();
    const willReconnect = !this.intentionallyClosed && this.shouldReconnect;
    if (this.pendingNewChat) {
      clearTimeout(this.pendingNewChat.timer);
      this.pendingNewChat.reject(new Error("socket closed"));
      this.pendingNewChat = null;
    }
    this.rejectAllTranscriptions("socket closed");
    if (!willReconnect) {
      for (const pending of this.pendingWebUIRequests.values()) {
        clearTimeout(pending.timer);
        pending.reject(
          new WebUIMutationError(503, "Socket closed before WebUI response"),
        );
      }
      this.pendingWebUIRequests.clear();
      for (const pending of this.pendingWritingBindings.values()) {
        clearTimeout(pending.timer);
        pending.reject(new Error("Socket closed before writing session bind"));
      }
      this.pendingWritingBindings.clear();
      this.writingBindingPromises.clear();
    }
    for (const pending of this.pendingSystemCommands.values()) {
      clearTimeout(pending.timer);
      pending.reject(new Error("socket closed"));
    }
    this.pendingSystemCommands.clear();
    // Surface structured reasons *before* reconnect logic so the UI can
    // display the error even while the client transparently reconnects.
    // Browsers populate ``CloseEvent.code`` with the wire-level close code;
    // 1009 = Message Too Big (server's max frame guard).
    const unacknowledged = Array.from(this.socketPendingMessageSendKeys)
      .map((key) => this.pendingMessageSends.get(key))
      .filter((pending): pending is PendingMessageSend => pending !== undefined);
    if (event?.code === 1009) {
      const soleKey = unacknowledged.length === 1
        ? this.runSendKey(unacknowledged[0].chatId, unacknowledged[0].turnId)
        : null;
      if (
        unacknowledged.length === 1
        && this.lastSocketMessageSendKey === soleKey
      ) {
        const [rejected] = unacknowledged;
        this.recordRunRejection(rejected.chatId, rejected.turnId);
        this.emitError({
          kind: "message_too_big",
          chatId: rejected.chatId,
          turnId: rejected.turnId,
        });
        this.dispatch(rejected.chatId, {
          event: "error",
          detail: "message_too_big",
          chat_id: rejected.chatId,
          turn_id: rejected.turnId,
        });
      } else {
        // A close frame identifies no offending application message. Never
        // roll back multiple chats merely because they shared one socket.
        this.emitError({ kind: "message_too_big" });
      }
    }
    for (const pending of unacknowledged) {
      const current = this.pendingMessageSends.get(
        this.runSendKey(pending.chatId, pending.turnId),
      );
      if (current?.state === "sent") current.state = "unknown";
    }
    this.socketPendingMessageSendKeys.clear();
    this.lastSocketMessageSendKey = null;
    if (!willReconnect) {
      this.setStatus("closed");
      return;
    }
    this.scheduleReconnect();
  }

  private emitError(error: StreamError): void {
    // Isolate subscribers so a throwing handler cannot abort the surrounding
    // ``handleClose`` flow (which still owes us a reconnect decision + status
    // update). We deliberately swallow here: error reporting is best-effort
    // and must never be allowed to compound the failure it's reporting.
    for (const handler of this.errorHandlers) {
      try {
        handler(error);
      } catch {
        // best-effort: subscriber fault must not stall transport bookkeeping
      }
    }
  }

  private resolveTranscription(requestId: string, text: string): void {
    const pending = this.pendingTranscriptions.get(requestId);
    if (!pending) return;
    clearTimeout(pending.timer);
    this.pendingTranscriptions.delete(requestId);
    pending.resolve(text);
  }

  private rejectTranscription(requestId: string | undefined, detail: string): void {
    if (!requestId) {
      this.rejectAllTranscriptions(detail);
      return;
    }
    const pending = this.pendingTranscriptions.get(requestId);
    if (!pending) return;
    clearTimeout(pending.timer);
    this.pendingTranscriptions.delete(requestId);
    pending.reject(new Error(detail));
  }

  private rejectAllTranscriptions(detail: string): void {
    for (const [requestId, pending] of this.pendingTranscriptions) {
      clearTimeout(pending.timer);
      pending.reject(new Error(detail));
      this.pendingTranscriptions.delete(requestId);
    }
  }

  private resolveSystemCommand(turnId: string): void {
    const pending = this.pendingSystemCommands.get(turnId);
    if (!pending) return;
    clearTimeout(pending.timer);
    this.pendingSystemCommands.delete(turnId);
    pending.resolve();
  }

  private rejectSystemCommand(turnId: string, detail: string): void {
    const pending = this.pendingSystemCommands.get(turnId);
    if (!pending) return;
    clearTimeout(pending.timer);
    this.pendingSystemCommands.delete(turnId);
    pending.reject(new Error(detail));
  }

  private scheduleReconnect(): void {
    this.clearRunStatusesForReconnect();
    this.setStatus("reconnecting");
    const attempt = this.reconnectAttempts++;
    // Exponential backoff: 0.5s, 1s, 2s, 4s, capped.
    const delay = Math.min(500 * 2 ** attempt, this.maxBackoffMs);
    this.reconnectTimer = setTimeout(async () => {
      this.reconnectTimer = null;
      if (this.options.onReauth) {
        try {
          const refreshed = await this.options.onReauth();
          if (refreshed) this.currentUrl = refreshed;
        } catch {
          // fall through to retry with current URL
        }
      }
      this.connect();
    }, delay);
  }

  private queueSend(frame: Outbound): void {
    if (this.socket?.readyState === WS_OPEN) {
      this.rawSend(frame);
    } else {
      this.sendQueue.push(frame);
    }
  }

  private clearTemporaryChats(): void {
    for (const chatId of [...this.temporaryChatIds]) {
      this.forgetTemporaryChat(chatId);
    }
  }

  private forgetTemporaryChat(chatId: string): void {
    this.temporaryChatIds.delete(chatId);
    this.knownChats.delete(chatId);
    this.chatHandlers.delete(chatId);
    this.pendingInboundByChat.delete(chatId);
    const wasRunning = this.runStartedAtByChatId.delete(chatId);
    this.runGenerationByChatId.delete(chatId);
    this.latestRunTurnIdByChatId.delete(chatId);
    this.unsettledRunTurnIdsByChatId.delete(chatId);
    this.canonicalCompletedTurnIdsByChatId.delete(chatId);
    this.goalStateByChatId.delete(chatId);
    for (const key of [...this.runStartedAtByTurnKey.keys()]) {
      if (key.startsWith(`${chatId}\u0000`)) this.runStartedAtByTurnKey.delete(key);
    }
    for (const [key, pending] of [...this.pendingMessageSends]) {
      if (pending.chatId !== chatId) continue;
      this.pendingMessageSends.delete(key);
      this.socketPendingMessageSendKeys.delete(key);
    }
    this.sendQueue = this.sendQueue.filter((frame) => (
      !("chat_id" in frame) || frame.chat_id !== chatId
    ));
    if (this.lastSocketMessageSendKey?.startsWith(`${chatId}\u0000`)) {
      this.lastSocketMessageSendKey = null;
    }
    if (wasRunning) this.emitRunStatus(chatId, null);
  }

  private frameFitsTransport(frame: Outbound): boolean {
    if (this.maxFrameBytes === undefined) return true;
    return new TextEncoder().encode(JSON.stringify(frame)).byteLength <= this.maxFrameBytes;
  }

  private rawSend(frame: Outbound): void {
    if (!this.socket) return;
    try {
      this.socket.send(JSON.stringify(frame));
      this.lastSocketMessageSendKey = null;
      if (frame.type === "message" && frame.turn_id) {
        const key = this.runSendKey(frame.chat_id, frame.turn_id);
        const pending = this.pendingMessageSends.get(key);
        if (pending) {
          pending.state = "sent";
          this.socketPendingMessageSendKeys.add(key);
          this.lastSocketMessageSendKey = key;
        }
      }
    } catch {
      // Send failure will materialize as a close; queue the frame for retry.
      this.sendQueue.push(frame);
    }
  }

  private rawSendSerialized(serializedFrame: string): void {
    if (!this.socket) return;
    try {
      this.socket.send(serializedFrame);
    } catch {
      // The pending request remains available for the next successful reconnect.
    }
  }
}
