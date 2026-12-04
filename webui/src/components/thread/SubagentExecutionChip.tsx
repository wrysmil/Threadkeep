import { Loader2, Users } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  statusLabel,
} from "@/components/thread/SubagentExecutionActivity";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { AgentGlyph } from "@/components/ui/agent-glyph";
import { isTerminalExecutionStatus } from "@/features/subagent-execution/reducer";
import type { SubagentExecutionState } from "@/features/subagent-execution/types";
import { cn } from "@/lib/utils";

function chipStatusTone(status: string): string {
  if (status === "succeeded") return "text-emerald-700/90 dark:text-emerald-300";
  if (status === "failed") return "text-destructive";
  if (status === "interrupted" || status === "queued") {
    return "text-amber-700/90 dark:text-amber-200";
  }
  if (status === "running") return "text-primary/85";
  return "text-muted-foreground";
}

/**
 * 顶栏「N 个子智能体」计数入口：只在当前会话真的有子 Agent 调用时出现。
 * 点击弹出列表，点某一条定位并展开主对话里的内联执行块；不新增任何 mutation。
 */
export function SubagentExecutionChip({
  executions,
  agentIconById,
  onOpen,
}: {
  executions: readonly SubagentExecutionState[];
  agentIconById?: Readonly<Record<string, string>>;
  onOpen: (invocationId: string) => void;
}) {
  const { t } = useTranslation();
  if (executions.length === 0) return null;

  const activeCount = executions.filter(
    (state) => !isTerminalExecutionStatus(state.snapshot.status),
  ).length;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          data-testid="subagent-execution-chip"
          aria-label={t("thread.subagentExecution.chipAria", {
            defaultValue: "Sub-agent list",
          })}
          className="motion-fade-in-up flex shrink-0 items-center gap-1 rounded-md px-1.5 py-1 text-[12px] font-medium text-muted-foreground transition-colors hover:bg-accent/35 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/55"
        >
          {activeCount > 0 ? (
            <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary/85" aria-hidden />
          ) : (
            <Users className="h-3.5 w-3.5 shrink-0" aria-hidden />
          )}
          <span className="max-w-[12rem] truncate">
            {t("thread.subagentExecution.chip", {
              count: executions.length,
              defaultValue: "{{count}} sub-agents",
            })}
          </span>
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        className="w-[min(24rem,var(--radix-dropdown-menu-content-available-width))]"
      >
        {executions.map((state, index) => {
          const snapshot = state.snapshot;
          const status = statusLabel(snapshot.status, t);
          const icon = snapshot.agentId ? agentIconById?.[snapshot.agentId] ?? "" : "";
          return (
            <DropdownMenuItem
              key={snapshot.invocationId}
              data-testid={`subagent-execution-chip-item-${snapshot.invocationId}`}
              className="motion-fade-in-up items-start gap-2 py-2"
              style={{ animationDelay: `${Math.min(index, 8) * 20}ms` }}
              onSelect={() => onOpen(snapshot.invocationId)}
            >
              <span className="mt-0.5 grid h-4 w-4 shrink-0 place-items-center" aria-hidden>
                <AgentGlyph icon={icon} size={14} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[12px] font-medium text-foreground/90">
                  {snapshot.title}
                </span>
                <span className="flex min-w-0 items-center gap-1 text-[11px] text-muted-foreground">
                  <span className="truncate">
                    {snapshot.agentId
                      ? snapshot.agentName
                      : t("thread.subagentExecution.genericAgent", {
                          defaultValue: "General Agent",
                        })}
                  </span>
                  <span aria-hidden>·</span>
                  <span className={cn("shrink-0", chipStatusTone(snapshot.status))}>{status}</span>
                </span>
              </span>
            </DropdownMenuItem>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
