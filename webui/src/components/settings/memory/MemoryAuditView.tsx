import { useCallback, useEffect, useState } from "react";
import { Archive, CheckCheck, GitMerge, Loader2, RotateCcw, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  listMemoryChanges,
  listMemories,
  restoreMemory,
  reviewMemory,
  type MemoryChangeAction,
  type MemoryChangeRecord,
} from "@/lib/api";
import type { MemoryPayload } from "@/lib/types";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";
import { useMemoryCopy, useMemoryList } from "./MemoryPresentation";

const ACTION_META: Record<
  MemoryChangeAction,
  { label: string; icon: typeof GitMerge; tone: string }
> = {
  merge: { label: "合并", icon: GitMerge, tone: "text-sky-600 dark:text-sky-400" },
  archive: { label: "归档", icon: Archive, tone: "text-amber-600 dark:text-amber-400" },
  delete: { label: "删除", icon: Trash2, tone: "text-rose-600 dark:text-rose-400" },
};

function formatWhen(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const parts = new Intl.DateTimeFormat("en-CA", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date);
  const p = (t: Intl.DateTimeFormatPartTypes) => parts.find((e) => e.type === t)?.value ?? "";
  return `${p("year")}-${p("month")}-${p("day")} ${p("hour")}:${p("minute")}`;
}

export function MemoryAuditView() {
  const { text } = useMemoryCopy();
  const { client, token } = useClient();

  const loadDue = useCallback(
    () => listMemories(token, { order: "updated", limit: 200 }),
    [token],
  );
  const { result, loading, error, refresh } = useMemoryList(loadDue, 0);

  const [changes, setChanges] = useState<MemoryChangeRecord[]>([]);
  const [changesLoading, setChangesLoading] = useState(true);
  const [changesError, setChangesError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const reloadChanges = useCallback(async () => {
    setChangesLoading(true);
    try {
      const res = await listMemoryChanges(token, { limit: 100 });
      setChanges(res.items);
      setChangesError(null);
    } catch (reason) {
      setChangesError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setChangesLoading(false);
    }
  }, [token]);

  // 初次加载
  useEffect(() => { void reloadChanges(); }, [reloadChanges]);

  const items = result.items;
  const active = items.filter((m) => !m.expires_at && !m.superseded_by);
  const archived = items.filter((m) => m.expires_at);
  const due = active.filter((m) => m.review_due);

  const afterMutation = useCallback(() => {
    refresh();
    void reloadChanges();
  }, [refresh, reloadChanges]);

  const confirmOne = async (memory: MemoryPayload) => {
    setBusy(true);
    try {
      await reviewMemory(client, memory.id);
      notifySaved();
      afterMutation();
    } catch (reason) {
      notifySaveFailed(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };

  const confirmAll = async () => {
    if (due.length === 0) return;
    setBusy(true);
    try {
      await Promise.all(due.map((m) => reviewMemory(client, m.id)));
      notifySaved();
      afterMutation();
    } catch (reason) {
      notifySaveFailed(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };

  const restore = async (memory: MemoryPayload) => {
    setBusy(true);
    try {
      await restoreMemory(client, memory.id);
      notifySaved();
      afterMutation();
    } catch (reason) {
      notifySaveFailed(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };

  const stats = [
    { label: text("总计", "Total"), value: items.length },
    { label: text("活跃", "Active"), value: active.length },
    { label: text("已归档", "Archived"), value: archived.length },
    { label: text("待复核", "Review due"), value: due.length },
  ];

  return (
    <div className="flex flex-col gap-4">
      {/* 统计卡 */}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {stats.map((s) => (
          <div key={s.label} className="rounded-lg border border-border/60 bg-muted/20 px-3 py-2.5">
            <div className="text-[11px] text-muted-foreground">{s.label}</div>
            <div className="text-lg font-semibold tabular-nums">{s.value}</div>
          </div>
        ))}
      </div>

      {error && (
        <div role="alert" className="rounded-lg bg-destructive/5 px-4 py-3 text-[13px] text-destructive">
          {error}
          <Button variant="ghost" size="sm" onClick={refresh}>{text("重试", "Retry")}</Button>
        </div>
      )}

      {/* 待复核 */}
      <section className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <h3 className="text-[13px] font-medium">
            {text("到期待复核", "Due for review")}
            {due.length > 0 && <span className="ml-1.5 text-muted-foreground">({due.length})</span>}
          </h3>
          {due.length > 0 && (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => void confirmAll()}>
              {busy ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" aria-hidden /> : <CheckCheck className="mr-1.5 h-3.5 w-3.5" aria-hidden />}
              {text("全部确认", "Confirm all")}
            </Button>
          )}
        </div>
        {loading ? (
          <div className="flex justify-center py-6"><Loader2 className="h-4 w-4 animate-spin text-muted-foreground" aria-label={text("加载中", "Loading")} /></div>
        ) : due.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border/60 px-3 py-4 text-center text-[12px] text-muted-foreground">
            {text("没有到期待复核的记忆。", "No memories due for review.")}
          </p>
        ) : (
          <ul className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/60">
            {due.map((m) => (
              <li key={m.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <div className="min-w-0">
                  <div className="truncate text-[13px]">{m.content}</div>
                  <div className="mt-0.5 text-[11px] text-muted-foreground">
                    {text("上次复核", "Last reviewed")}：{m.last_reviewed_at ? formatWhen(m.last_reviewed_at) : text("从未", "Never")}
                  </div>
                </div>
                <Button size="sm" variant="outline" disabled={busy} onClick={() => void confirmOne(m)}>
                  {text("确认通过", "Confirm")}
                </Button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* 已归档 */}
      {archived.length > 0 && (
        <section className="flex flex-col gap-2">
          <h3 className="text-[13px] font-medium">
            {text("已归档（可恢复）", "Archived (restorable)")}
            <span className="ml-1.5 text-muted-foreground">({archived.length})</span>
          </h3>
          <ul className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/60">
            {archived.map((m) => (
              <li key={m.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <div className="min-w-0">
                  <div className="truncate text-[13px] text-muted-foreground">{m.content}</div>
                  <div className="mt-0.5 text-[11px] text-muted-foreground">
                    {text("归档于", "Archived")}：{m.expires_at ? formatWhen(m.expires_at) : "—"}
                  </div>
                </div>
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => void restore(m)}>
                  <RotateCcw className="mr-1.5 h-3.5 w-3.5" aria-hidden />
                  {text("恢复", "Restore")}
                </Button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* 变更流水 */}
      <section className="flex flex-col gap-2">
        <h3 className="text-[13px] font-medium">{text("最近变更", "Recent changes")}</h3>
        {changesError ? (
          <p className="text-[12px] text-destructive">{changesError}</p>
        ) : changesLoading ? (
          <div className="flex justify-center py-6"><Loader2 className="h-4 w-4 animate-spin text-muted-foreground" aria-label={text("加载中", "Loading")} /></div>
        ) : changes.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border/60 px-3 py-4 text-center text-[12px] text-muted-foreground">
            {text("还没有变更记录。盘账合并/归档或删除记忆后会记录在这里。", "No change records yet. Consolidation merges/archives and deletions appear here.")}
          </p>
        ) : (
          <ul className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/60">
            {changes.map((c) => {
              const meta = ACTION_META[c.action];
              const Icon = meta.icon;
              return (
                <li key={c.id} className="flex items-start gap-2.5 px-3 py-2">
                  <Icon className={cn("mt-0.5 h-3.5 w-3.5 shrink-0", meta.tone)} aria-hidden />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span className={cn("text-[11px] font-medium", meta.tone)}>{meta.label}</span>
                      <span className="truncate text-[13px]">{c.summary}</span>
                    </div>
                    <div className="mt-0.5 text-[11px] text-muted-foreground">
                      {formatWhen(c.created_at)}
                      <span className="mx-1">·</span>
                      {c.source === "cron" ? text("自动盘账", "Auto consolidation") : c.source === "manual_cmd" ? text("手动盘账", "Manual consolidation") : c.source === "manual_delete" ? text("手动删除", "Manual delete") : c.source === "tool_delete" ? text("工具删除", "Tool delete") : c.source}
                    </div>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
