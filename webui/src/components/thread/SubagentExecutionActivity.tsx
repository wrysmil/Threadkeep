import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";
import {
  Ban,
  CheckCircle2,
  ChevronRight,
  CircleDot,
  CircleOff,
  Loader2,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import { GenericToolRun } from "@/components/thread/activity/GenericToolRun";
import type { GenericToolRunItem } from "@/components/thread/activity/generic-tool-model";
import { MarkdownText } from "@/components/MarkdownText";
import { AgentGlyph } from "@/components/ui/agent-glyph";
import { isTerminalExecutionStatus } from "@/features/subagent-execution/reducer";
import type {
  ExecutionActivity,
  ExecutionActivityStatus,
  ExecutionPhase,
  ExecutionSnapshot,
  ExecutionStatus,
  SubagentExecutionState,
} from "@/features/subagent-execution/types";
import { cn } from "@/lib/utils";

export interface SubagentExecutionEntryValue {
  capability: boolean;
  byInvocationId: Readonly<Record<string, SubagentExecutionState>>;
  invocationIdByToolCallId: Readonly<Record<string, string>>;
  /** 档案 id → 该 Agent 配置的图标；缺失时回退到内置默认图标。 */
  agentIconById?: Readonly<Record<string, string>>;
  /** chip / 工作台跳转：递增 seq 让对应内联块强制展开。 */
  revealRequest?: { invocationId: string; seq: number } | null;
  /** 定位到某条内联执行块（不再打开右侧详情）。 */
  onOpen: (invocationId: string) => void;
}

/** 内置默认 Agent 图标，与 Agent 编辑器里的兜底保持一致。 */
export { DEFAULT_AGENT_ICON } from "@/lib/agents/icons";

const SubagentExecutionEntryContext = createContext<SubagentExecutionEntryValue | null>(null);

export function SubagentExecutionEntryProvider({
  value,
  children,
}: {
  value: SubagentExecutionEntryValue;
  children: ReactNode;
}) {
  return (
    <SubagentExecutionEntryContext.Provider value={value}>
      {children}
    </SubagentExecutionEntryContext.Provider>
  );
}

export function useSubagentExecutionEntryValue(): SubagentExecutionEntryValue | null {
  return useContext(SubagentExecutionEntryContext);
}

function formatUnit(
  value: number,
  unit: "hour" | "minute" | "second" | "millisecond",
  locale: string,
): string {
  try {
    return new Intl.NumberFormat(locale, {
      style: "unit",
      unit,
      unitDisplay: "short",
    }).format(value);
  } catch {
    const suffix =
      unit === "hour" ? "h" : unit === "minute" ? "m" : unit === "millisecond" ? "ms" : "s";
    return `${value}${suffix}`;
  }
}

function formatDuration(
  ms: number | null | undefined,
  locale: string,
): string | null {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return null;
  // 本地工具（read_file 等）单次常只有几毫秒，取整到整秒会全塌成 "0 sec"，
  // 亚秒时长改用毫秒显示，避免看起来像坏了。
  if (ms < 1000) return formatUnit(Math.max(1, Math.round(ms)), "millisecond", locale);
  const seconds = Math.floor(ms / 1000);
  if (seconds < 60) return formatUnit(seconds, "second", locale);
  const minutes = Math.floor(seconds / 60);
  const remainingSeconds = seconds % 60;
  if (minutes < 60) {
    return `${formatUnit(minutes, "minute", locale)} ${formatUnit(remainingSeconds, "second", locale)}`;
  }
  const hours = Math.floor(minutes / 60);
  return `${formatUnit(hours, "hour", locale)} ${formatUnit(minutes % 60, "minute", locale)}`;
}

function executionElapsedMs(snapshot: ExecutionSnapshot, nowMs: number): number | null {
  if (snapshot.status === "queued") return snapshot.queueDurationMs;
  if (snapshot.durationMs !== null) return snapshot.durationMs;
  if (!snapshot.startedAt) return null;
  const startedAt = Date.parse(snapshot.startedAt);
  if (!Number.isFinite(startedAt)) return null;
  return Math.max(0, nowMs - startedAt);
}

/** 活动行状态的配色；运行中只显示转圈，终态保留文字。 */
function entryStatusTone(status: ExecutionStatus): string {
  if (status === "succeeded") return "text-emerald-700/90 dark:text-emerald-300";
  if (status === "failed") return "text-destructive";
  if (status === "interrupted" || status === "queued") {
    return "text-amber-700/90 dark:text-amber-200";
  }
  if (status === "running") return "text-primary/85";
  return "text-muted-foreground";
}

/** Agent 图标底色跟着运行状态走，图标本身始终是 Agent 语义。 */
function entryIconTone(status: ExecutionStatus): string {
  if (status === "succeeded") {
    return "bg-emerald-500/10 text-emerald-700 ring-emerald-600/25 dark:text-emerald-300";
  }
  if (status === "failed") return "bg-destructive/10 text-destructive ring-destructive/25";
  if (status === "interrupted" || status === "queued") {
    return "bg-amber-500/10 text-amber-700 ring-amber-600/25 dark:text-amber-200";
  }
  if (status === "cancelled") return "bg-muted text-muted-foreground ring-border";
  return "bg-primary/10 text-primary ring-primary/25";
}

/**
 * Agent 图标：优先用档案里配置的图标（lucide、emoji 或图片路径），没有就用内置默认图标。
 * 图标只做身份展示，状态由转圈/文字与配色表达。
 */


function activityIcon(activity: ExecutionActivity): LucideIcon {
  if (activity.kind === "progress") return CircleDot;
  if (activity.status === "running") return Loader2;
  if (activity.status === "succeeded") return CheckCircle2;
  if (activity.status === "failed") return XCircle;
  if (activity.status === "cancelled") return Ban;
  return CircleOff;
}

export function statusLabel(
  status: ExecutionStatus,
  t: (key: string, options?: { defaultValue?: string }) => string,
): string {
  return t(`thread.subagentExecution.status.${status}`, {
    defaultValue: status,
  });
}

export function activityStatusLabel(
  status: ExecutionActivityStatus,
  t: (key: string, options?: { defaultValue?: string }) => string,
): string {
  return t(`thread.subagentExecution.activityStatus.${status}`, {
    defaultValue: status,
  });
}

function phaseLabel(
  phase: ExecutionPhase,
  t: (key: string, options?: { defaultValue?: string }) => string,
): string {
  return t(`thread.subagentExecution.phase.${phase}`, { defaultValue: phase });
}

/** 结果只给一行：去掉 Markdown 标记后取第一段非空行，完整内容可原处展开。 */
function resultHeadline(summary: string): string {
  const lines = summary
    .split(/\r?\n/)
    .map((value) => value.trim())
    .filter((value) => value.length > 0);
  const clean = (value: string) => value
    .replace(/^#{1,6}\s*/, "")
    .replace(/^[-*+]\s*/, "")
    .replace(/[`*_]/g, "")
    .trim();
  // 标题行本身没有信息量，优先给第一行正文；整段只有标题时才退回标题。
  const body = lines.find((value) => !/^#{1,6}\s/.test(value));
  return clean(body ?? lines[0] ?? "");
}

export function SubagentExecutionActivity({
  activity,
  nowMs = Date.now(),
  style,
}: {
  activity: ExecutionActivity;
  nowMs?: number;
  /** 行入场动画的 stagger 延迟。 */
  style?: CSSProperties;
}) {
  const { t, i18n } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const Icon = activityIcon(activity);
  const totalMs = activity.finishedAt
    ? Date.parse(activity.finishedAt) - Date.parse(activity.startedAt)
    : nowMs - Date.parse(activity.startedAt);
  const duration = formatDuration(
    Number.isFinite(totalMs) ? totalMs : null,
    i18n.resolvedLanguage ?? i18n.language,
  );
  const active = activity.status === "running";
  // 摘要只在服务端做过白名单投影，前端原样展示即可；两者都没有时不给出可点控件。
  const hasSummary = Boolean(activity.detail || activity.output);
  const truncated =
    activity.detail?.endsWith("…") === true || activity.output?.endsWith("…") === true;

  const primary = activity.label || activity.toolName || "";
  const headline = activity.detail ? `${primary} · ${activity.detail}` : primary;
  const failed = activity.status === "failed" || activity.status === "interrupted";
  return (
      <li
        className="motion-fade-in-up flex items-start gap-2 py-1"
        data-testid={`subagent-execution-activity-${activity.activityId}`}
        data-status={activity.status}
        style={style}
      >
        <span
          className={cn(
            "mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded-full",
            activity.status === "succeeded" && "text-emerald-600/80",
            activity.status === "failed" && "text-destructive",
            activity.status === "cancelled" && "text-muted-foreground",
            activity.status === "interrupted" && "text-amber-600/85",
            active && "text-muted-foreground",
          )}
          aria-hidden
        >
          <Icon className={cn("h-3.5 w-3.5", active && "animate-spin")} />
        </span>
        <span className="min-w-0 flex-1">
          {hasSummary ? (
            <button
              type="button"
              aria-expanded={expanded}
              aria-label={t("thread.subagentExecution.detailToggle", {
                defaultValue: "Show parameters and output",
              })}
              onClick={() => setExpanded((current) => !current)}
              className="block w-full truncate rounded-control text-left text-[12px] leading-5 text-foreground/85 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/55"
            >
              {headline}
            </button>
          ) : (
            <span className="block truncate text-[12px] leading-5 text-foreground/85">
              {headline}
            </span>
          )}
          <span className="sr-only">{activityStatusLabel(activity.status, t)}</span>
          {failed && activity.output ? (
            <span className="block truncate text-[11px] text-destructive/90">
              {activity.output}
            </span>
          ) : null}
          {expanded && hasSummary ? (
            <div className="motion-fade-in-up mt-1 space-y-1.5 rounded-control bg-muted/40 px-2 py-1.5">
              <ActivitySummary
                label={t("thread.subagentExecution.parameters", { defaultValue: "Parameters" })}
                value={activity.detail}
              />
              <ActivitySummary
                label={t("thread.subagentExecution.toolOutput", { defaultValue: "Output" })}
                value={activity.output}
              />
              {truncated ? (
                <p className="text-[10px] text-muted-foreground">
                  {t("thread.subagentExecution.truncated", { defaultValue: "Content truncated" })}
                </p>
              ) : null}
            </div>
          ) : null}
        </span>
        {duration ? (
          <span className="mt-0.5 shrink-0 text-[11px] tabular-nums text-muted-foreground" aria-hidden>
            {duration}
          </span>
        ) : null}
      </li>
  );
}

function ActivitySummary({ label, value }: { label: string; value: string | null }) {
  if (!value) return null;
  return (
    <div className="min-w-0">
      <span className="block text-[10px] text-muted-foreground">{label}</span>
      <p className="break-words font-mono text-[11px] leading-4 text-foreground/75">{value}</p>
    </div>
  );
}

export function SubagentExecutionEntry({ item, invocationId: directId }: {
  item?: GenericToolRunItem;
  invocationId?: string;
}) {
  const { t, i18n } = useTranslation();
  const context = useSubagentExecutionEntryValue();
  const invocationId = directId ?? (item?.toolCallId
    ? context?.invocationIdByToolCallId[item.toolCallId]
    : undefined);
  const execution = invocationId ? context?.byInvocationId[invocationId] ?? null : null;
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [userToggled, setUserToggled] = useState(false);
  const [openLocal, setOpenLocal] = useState(false);
  const [showFullResult, setShowFullResult] = useState(false);
  const timelineRef = useRef<HTMLOListElement | null>(null);

  const status = execution?.snapshot.status;
  useEffect(() => {
    if (status !== "running") return undefined;
    setNowMs(Date.now());
    const interval = window.setInterval(() => setNowMs(Date.now()), 1_000);
    return () => window.clearInterval(interval);
  }, [status]);

  const terminal = execution ? isTerminalExecutionStatus(execution.snapshot.status) : false;
  // 运行中默认展开、结束后自动收起；用户手动切换过之后以用户的选择为准。
  const expanded = userToggled ? openLocal : !terminal;
  const activities = execution?.activities ?? [];
  const lastActivityId = activities.length
    ? activities[activities.length - 1].activityId
    : null;
  const revealRequest = context?.revealRequest ?? null;
  const revealSeq = revealRequest && revealRequest.invocationId === invocationId
    ? revealRequest.seq
    : null;

  // chip / 工作台跳过来时强制展开一次；之后仍可手动收起。
  useEffect(() => {
    if (revealSeq === null) return;
    setUserToggled(true);
    setOpenLocal(true);
  }, [revealSeq]);

  useLayoutEffect(() => {
    if (!expanded || terminal) return;
    const element = timelineRef.current;
    if (!element) return;
    element.scrollTop = element.scrollHeight;
  }, [expanded, terminal, activities.length, lastActivityId]);

  // Old gateways keep the original generic row with no extra affordance.
  if (!context || !context.capability) {
    return item ? <GenericToolRun items={[item]} /> : null;
  }

  // Legacy chats have no trustworthy association. Keep the original generic row
  // visible and explicitly say that execution details are unavailable.
  if (!execution || !invocationId) {
    return item ? (
      <div data-testid="subagent-execution-unavailable">
        <GenericToolRun items={[item]} />
        <p className="pl-[1.625rem] text-[11px] text-muted-foreground">
          {t("thread.subagentExecution.unavailable", { defaultValue: "No execution details" })}
        </p>
      </div>
    ) : null;
  }

  const snapshot = execution.snapshot;
  const elapsed = formatDuration(
    executionElapsedMs(snapshot, nowMs),
    i18n.resolvedLanguage ?? i18n.language,
  );
  const statusText = statusLabel(snapshot.status, t);
  // 有档案就用档案名（如「通用助理」「资料研究」）；没有档案就是通用 Agent。
  const agentLabel = snapshot.agentId
    ? snapshot.agentName
    : t("thread.subagentExecution.genericAgent", { defaultValue: "General Agent" });
  const agentIcon = snapshot.agentId
    ? context?.agentIconById?.[snapshot.agentId] ?? ""
    : "";

  const sortedActivities = [...activities].sort((left, right) => {
    const started = left.startedAt.localeCompare(right.startedAt);
    return started !== 0 ? started : left.activityId.localeCompare(right.activityId);
  });
  // 终态不再显示过时的进行中动作，只保留已完成工具数；运行中才给「现在在做什么」。
  const subtitle = terminal
    ? snapshot.completedToolCount > 0
      ? t("thread.subagentExecution.activitySummaryNoAction", {
          count: snapshot.completedToolCount,
          defaultValue: "{{count}} tool calls completed",
        })
      : null
    : snapshot.lastAction ?? phaseLabel(snapshot.phase, t);
  const resultLine = terminal && snapshot.result
    ? resultHeadline(snapshot.result.summary)
    : "";
  const toggleExpanded = () => {
    setUserToggled(true);
    setOpenLocal(!expanded);
  };
  const revealFullResult = () => {
    setShowFullResult((current) => !current);
  };

  return (
    <div className="motion-fade-in-up min-w-0" data-testid="subagent-execution-block">
      <div className="flex items-start gap-1">
        <button
          type="button"
          data-testid="subagent-execution-entry"
          data-invocation-id={snapshot.invocationId}
          data-status={snapshot.status}
          aria-expanded={expanded}
          aria-label={t("thread.subagentExecution.entryAria", {
            agent: snapshot.agentName,
            title: snapshot.title,
            status: statusText,
            defaultValue: "{{agent}} · {{title}} · {{status}}",
          })}
          className="group flex min-w-0 flex-1 items-center gap-2 rounded-control px-1 py-1 text-left text-[13px] leading-5 transition-colors hover:bg-accent/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/55"
          onClick={toggleExpanded}
        >
          <span className="sr-only" role="status" aria-live="polite">{statusText}</span>
          <span
            className={cn(
              "grid h-5 w-5 shrink-0 place-items-center rounded-md ring-1",
              entryIconTone(snapshot.status),
            )}
            aria-hidden
          >
            <AgentGlyph icon={agentIcon} size={14} />
          </span>
          <span className="min-w-0 flex-1 truncate">
            <span className="font-medium text-foreground/90">{agentLabel}</span>
            <span className="text-muted-foreground"> · </span>
            <span className="text-foreground/80">{snapshot.title}</span>
            {snapshot.status === "running" ? (
              <span
                data-testid="subagent-execution-running-spinner"
                aria-hidden
                className={cn("ml-1 inline-flex translate-y-[2px]", entryStatusTone(snapshot.status))}
              >
                <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" />
              </span>
            ) : (
              <span
                key={snapshot.status}
                className={cn(
                  "motion-scale-in ml-1 inline-block",
                  entryStatusTone(snapshot.status),
                )}
              >
                {statusText}
              </span>
            )}
            {elapsed ? (
              <span className="ml-1 tabular-nums text-muted-foreground" aria-hidden>· {elapsed}</span>
            ) : null}
          </span>
        </button>
        <button
          type="button"
          data-testid="subagent-execution-toggle"
          aria-expanded={expanded}
          aria-label={t("thread.subagentExecution.toggle", {
            defaultValue: "Expand or collapse execution",
          })}
          onClick={() => {
            toggleExpanded();
          }}
          className="mt-1 grid h-5 w-5 shrink-0 place-items-center rounded-control text-muted-foreground/70 transition-colors hover:bg-accent/40 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/55"
        >
          <ChevronRight
            className={cn("h-3.5 w-3.5 transition-transform", expanded && "rotate-90")}
            aria-hidden
          />
        </button>
      </div>
      {subtitle ? (
        <p className="pl-7 text-[11px] leading-4 text-muted-foreground">{subtitle}</p>
      ) : null}
      {expanded && sortedActivities.length > 0 ? (
        <ol
          ref={timelineRef}
          data-testid="subagent-execution-inline-timeline"
          className="motion-fade-in-up ml-7 max-h-[16rem] overflow-y-auto pr-1"
        >
          {sortedActivities.map((activity, index) => (
            <SubagentExecutionActivity
              key={activity.activityId}
              activity={activity}
              nowMs={nowMs}
              style={{ animationDelay: `${Math.min(index, 8) * 24}ms` }}
            />
          ))}
        </ol>
      ) : null}
      {resultLine ? (
        <div className="motion-fade-in-up mt-1 flex items-center gap-2 pl-7">
          <span
            data-testid="subagent-execution-result-line"
            className="min-w-0 flex-1 truncate text-[12px] text-muted-foreground"
          >
            {resultLine}
          </span>
          <button
            type="button"
            onClick={revealFullResult}
            aria-expanded={showFullResult}
            className="shrink-0 rounded-control px-1 text-[11px] text-primary/90 transition-colors hover:bg-accent/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/55"
          >
            {showFullResult
              ? t("thread.subagentExecution.collapseFull", { defaultValue: "Collapse" })
              : t("thread.subagentExecution.viewFull", { defaultValue: "View full" })}
          </button>
        </div>
      ) : null}
      {showFullResult && snapshot.result ? (
        <div
          data-testid="subagent-execution-full-result"
          className="motion-fade-in-up mt-1 ml-7 max-h-[22rem] overflow-y-auto rounded-control border border-border/50 bg-muted/25 px-3 py-2 text-[12px] leading-5 text-foreground/85"
        >
          <MarkdownText>{snapshot.result.summary}</MarkdownText>
          {snapshot.result.truncated ? (
            <p className="mt-2 text-[11px] text-muted-foreground">
              {t("thread.subagentExecution.truncated", { defaultValue: "Content truncated" })}
            </p>
          ) : null}
          {snapshot.result.errorMessage ? (
            <p className="mt-2 text-[11px] text-destructive">{snapshot.result.errorMessage}</p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

