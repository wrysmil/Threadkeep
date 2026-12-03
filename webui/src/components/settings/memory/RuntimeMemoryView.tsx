import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Globe, Loader2, Pencil, Plus, Search, Trash2 } from "lucide-react";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SelectMenu } from "@/components/ui/select-menu";
import {
  deleteRuntimeMemory,
  listRuntimeMemory,
  upsertRuntimeMemory,
  type RuntimeMemoryEntry,
  type RuntimeMemoryImportance,
  type RuntimeMemoryTarget,
  type RuntimeMemoryUsage,
  type RuntimeMemoryWorkspace,
} from "@/lib/api";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";
import {
  AddRuntimeMemoryDialog,
  type RuntimeMemoryDraft,
} from "./AddRuntimeMemoryDialog";

type Filter = "all" | RuntimeMemoryTarget;
type Payload = { items: RuntimeMemoryEntry[]; usage: RuntimeMemoryUsage | null };

const EMPTY: Payload = { items: [], usage: null };

const CARDS: Array<{
  target: RuntimeMemoryTarget;
  file: string;
  title: string;
  description: string;
  global?: boolean;
}> = [
  {
    target: "user",
    file: "USER.md",
    title: "用户画像",
    description: "身份、习惯与协作偏好（仅本地）",
    global: true,
  },
  {
    target: "memory",
    file: "MEMORY.md",
    title: "工作记忆",
    description: "项目事实与约定；超限时自动归档",
  },
];

const IMPORTANCE: Record<RuntimeMemoryImportance, { label: string; className: string }> = {
  critical: { label: "关键", className: "bg-amber-500/10 text-amber-700 dark:text-amber-400" },
  normal: { label: "普通", className: "bg-muted/80 text-muted-foreground" },
  low: { label: "低", className: "bg-muted/50 text-muted-foreground" },
};

function errorMessage(reason: unknown): string {
  return reason instanceof Error ? reason.message : String(reason);
}

/** 0 B / 4.0 KB —— 与记忆中心其余位置保持同一口径。 */
function formatBytes(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0 B";
  if (value < 1024) return `${value} B`;
  return `${(value / 1024).toFixed(1)} KB`;
}

/**
 * 运行时记忆（热记忆）管理：用户画像与工作记忆两张卡片 + 一张紧凑列表。
 *
 * 读取走认证 HTTP GET（两个归属各一次），写入与删除走 WebSocket mutation；
 * 每次写入后重新拉取两份数据，以服务端容量与去重结果为准。
 */
export function RuntimeMemoryView() {
  const { client, token } = useClient();
  const [filter, setFilter] = useState<Filter>("all");
  const [user, setUser] = useState<Payload>(EMPTY);
  const [memory, setMemory] = useState<Payload>(EMPTY);
  const [query, setQuery] = useState("");
  // 空串表示「当前工作区」；选中具体工作区只影响工作记忆，画像始终全局。
  const [workspace, setWorkspace] = useState("");
  const [workspaceOptions, setWorkspaceOptions] = useState<RuntimeMemoryWorkspace[]>([]);
  // 切换工作区后给一句确认，避免用户不确定「现在看的是哪个项目」。
  const [switchNotice, setSwitchNotice] = useState<string | null>(null);
  const [maintenanceNotice, setMaintenanceNotice] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [dialogTarget, setDialogTarget] = useState<RuntimeMemoryTarget>("user");
  const [editing, setEditing] = useState<RuntimeMemoryEntry | null>(null);
  const [saving, setSaving] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<RuntimeMemoryEntry | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestId = useRef(0);

  const refresh = useCallback(async () => {
    const id = ++requestId.current;
    setLoading(true);
    setError(null);
    try {
      const [userPayload, memoryPayload] = await Promise.all([
        listRuntimeMemory(token, "user"),
        listRuntimeMemory(token, "memory", workspace || undefined),
      ]);
      if (id !== requestId.current) return;
      setUser({ items: userPayload?.items ?? [], usage: userPayload?.usage ?? null });
      setMemory({ items: memoryPayload?.items ?? [], usage: memoryPayload?.usage ?? null });
      const options = (memoryPayload?.workspaces ?? []).filter(
        (option) => option.id !== "default",
      );
      setWorkspaceOptions(options);
      // 当前选中的工作区必须仍是有效选项：项目被移除或后端换了隔离键时，
      // 回落到第一个项目，避免下拉显示成裸 id。
      setWorkspace((current) =>
        options.some((option) => option.id === current) ? current : (options[0]?.id ?? ""),
      );
    } catch (reason) {
      if (id !== requestId.current) return;
      setUser(EMPTY);
      setMemory(EMPTY);
      setError(errorMessage(reason));
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [token, workspace]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (switchNotice === null) return;
    const timer = window.setTimeout(() => setSwitchNotice(null), 2400);
    return () => window.clearTimeout(timer);
  }, [switchNotice]);

  const byTarget: Record<RuntimeMemoryTarget, Payload> = { user, memory };

  const visible = useMemo(() => {
    const source =
      filter === "all" ? [...user.items, ...memory.items] : byTarget[filter].items;
    const needle = query.trim().toLowerCase();
    if (!needle) return source;
    return source.filter((entry) => entry.content.toLowerCase().includes(needle));
  }, [byTarget, filter, query, user.items, memory.items]);

  const total = user.items.length + memory.items.length;

  const openDialog = (target: RuntimeMemoryTarget) => {
    setEditing(null);
    setDialogTarget(target);
    setError(null);
    setDialogOpen(true);
  };

  const openEdit = (entry: RuntimeMemoryEntry) => {
    setEditing(entry);
    setDialogTarget(entry.target);
    setError(null);
    setDialogOpen(true);
  };

  const add = async (draft: RuntimeMemoryDraft) => {
    if (saving) return;
    setSaving(true);
    setError(null);
    setMaintenanceNotice(null);
    try {
      const result = await upsertRuntimeMemory(client, {
        act: editing ? "replace" : "add",
        ...(editing ? { old_text: editing.content } : {}),
        target: draft.target,
        content: draft.content,
        importance: draft.importance,
        // 工作记忆按当前选中的项目写入；画像始终是全局的，不带工作区。
        ...(draft.target === "memory" && workspace ? { workspace_id: workspace } : {}),
        ...(draft.target === "memory" && draft.branches.length > 0
          ? { branches: draft.branches }
          : {}),
      });
      setDialogOpen(false);
      setEditing(null);
      notifySaved();
      const maintenance = result?.maintenance;
      if (maintenance?.kind === "profile_compaction") {
        setMaintenanceNotice(`已合并 ${maintenance.compactedEntryIds.length} 条完整重复的用户画像。`);
      } else if (maintenance?.kind === "working_memory_archive") {
        setMaintenanceNotice(`已将 ${maintenance.archived.length} 条工作记忆移入同一工作区的记忆空间。`);
      }
      // 写完直接切到刚写的归属并清空搜索词，保证新条目当场可见。
      setFilter(draft.target);
      setQuery("");
      await refresh();
    } catch (reason) {
      const message = errorMessage(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setSaving(false);
    }
  };

  const confirmDelete = async () => {
    if (pendingDelete === null || deleting) return;
    setDeleting(true);
    setError(null);
    setMaintenanceNotice(null);
    try {
      await deleteRuntimeMemory(client, pendingDelete.id);
      setPendingDelete(null);
      notifySaved();
      await refresh();
    } catch (reason) {
      const message = errorMessage(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setDeleting(false);
    }
  };

  const chips: Array<{ value: Filter; label: string; count: number }> = [
    { value: "all", label: "全部", count: total },
    { value: "user", label: "用户画像", count: user.items.length },
    { value: "memory", label: "工作记忆", count: memory.items.length },
  ];

  return (
    <div className="flex flex-col gap-3.5">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-[15px] font-semibold text-foreground">运行时记忆</h2>
          <p className="mt-0.5 text-[12px] text-muted-foreground">
            每轮对话常驻的精简上下文。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <SelectMenu
            ariaLabel="查看工作区"
            className="w-[260px] max-w-[46vw]"
            value={workspace}
            disabled={filter === "user"}
            options={workspaceOptions.map((option) => ({ value: option.id, label: option.name }))}
            placeholder="（暂无项目）"
            onChange={(next) => {
              setWorkspace(next);
              setMaintenanceNotice(null);
              const name = workspaceOptions.find((option) => option.id === next)?.name;
              setSwitchNotice(name ? `已切换到「${name}」的工作记忆` : null);
            }}
          />
          <span className="rounded-full border border-border/60 px-2 py-0.5 text-[11px] tabular-nums text-muted-foreground transition-colors duration-150">
            {total} 条记忆
          </span>
          <Button
            type="button"
            size="sm"
            className="transition-transform duration-150 active:scale-[0.97]"
            onClick={() => openDialog(filter === "memory" ? "memory" : "user")}
          >
            <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden />
            新建
          </Button>
        </div>
      </header>

      {switchNotice !== null ? (
        <p
          aria-live="polite"
          className="animate-in fade-in-0 slide-in-from-top-1 text-[11px] text-muted-foreground"
        >
          {switchNotice}
        </p>
      ) : null}

      {maintenanceNotice !== null ? (
        <p role="status" className="text-[12px] text-muted-foreground">
          {maintenanceNotice}
        </p>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2">
        {CARDS.map((card) => {
          const payload = byTarget[card.target];
          const used = payload.usage?.used ?? 0;
          const limit = payload.usage?.limit ?? 0;
          const ratio = limit > 0 ? Math.min(1, used / limit) : 0;
          const selected = filter === card.target;
          return (
            <button
              key={card.target}
              type="button"
              aria-pressed={selected}
              onClick={() => setFilter(selected ? "all" : card.target)}
              className={cn(
                "group rounded-xl border bg-card p-3.5 text-left transition-all duration-200",
                "hover:-translate-y-px hover:shadow-sm active:translate-y-0",
                "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                selected
                  ? "border-primary/60 ring-1 ring-primary/20"
                  : "border-border/60 hover:border-border",
              )}
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
                    {card.file}
                  </span>
                  <div className="mt-0.5 flex items-center gap-1.5">
                    <h3 className="text-[14px] font-semibold text-foreground">{card.title}</h3>
                    {card.global ? (
                      <span
                        title="对所有工作区生效"
                        className="inline-flex items-center gap-1 rounded-full border border-border/60 bg-muted/50 px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground"
                      >
                        <Globe className="h-2.5 w-2.5" aria-hidden />
                        全局
                      </span>
                    ) : null}
                  </div>
                </div>
                <span className="rounded-md bg-muted/70 px-1.5 py-0.5 text-[11px] tabular-nums text-muted-foreground">
                  {payload.items.length}
                </span>
              </div>
              <div className="mt-2 flex items-baseline justify-between gap-2">
                <p className="truncate text-[11px] text-muted-foreground">{card.description}</p>
                <span className="shrink-0 text-[11px] tabular-nums text-muted-foreground">
                  {formatBytes(used)} / {formatBytes(limit)}
                </span>
              </div>
              <div className="mt-2 border-t border-border/60 pt-2">
                <div className="flex items-center justify-between gap-2 text-[11px] tabular-nums text-muted-foreground">
                  <span>条目 {payload.items.length}</span>
                  <span>
                    {used} / {limit || "—"} 字节
                  </span>
                </div>
                <div
                  className="mt-1.5 h-1 overflow-hidden rounded-full bg-muted"
                  role="presentation"
                >
                  <div
                    className={cn(
                      "h-full rounded-full bg-primary/70 transition-[width] duration-[420ms] ease-[cubic-bezier(0.22,1,0.36,1)]",
                      ratio >= 1 && "bg-destructive/70",
                    )}
                    style={{ width: `${Math.round(ratio * 100)}%` }}
                  />
                </div>
              </div>
            </button>
          );
        })}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div role="tablist" aria-label="运行时记忆范围" className="flex items-center gap-1.5">
          {chips.map((chip) => {
            const active = filter === chip.value;
            return (
              <button
                key={chip.value}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setFilter(chip.value)}
                className={cn(
                  "rounded-md px-2.5 py-1 text-[12px] transition-colors duration-150",
                  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  active
                    ? "bg-foreground/[0.06] font-medium text-foreground"
                    : "text-muted-foreground hover:bg-muted/60",
                )}
              >
                {chip.label}
                <span className="ml-1 tabular-nums text-muted-foreground">{chip.count}</span>
              </button>
            );
          })}
        </div>
        <div className="relative w-full max-w-[220px]">
          <Search
            className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
            aria-hidden
          />
          <Input
            aria-label="筛选运行时记忆"
            value={query}
            placeholder="筛选…"
            onChange={(event) => setQuery(event.target.value)}
            className="h-8 pl-7 text-[12px]"
          />
        </div>
      </div>

      {loading && visible.length === 0 ? (
        <div className="flex items-center justify-center gap-2 py-8 text-[12px] text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          加载中…
        </div>
      ) : visible.length === 0 ? (
        <p className="py-8 text-center text-[12px] text-muted-foreground">
          没有符合当前范围与查询条件的记忆。
        </p>
      ) : (
        <ul
          aria-label="运行时记忆条目"
          aria-busy={loading}
          className="divide-y divide-border/50 border-t border-border/50"
        >
          {visible.map((entry, index) => {
            const importance = IMPORTANCE[entry.importance] ?? IMPORTANCE.normal;
            return (
              <li
                key={entry.id}
                style={{ animationDelay: `${Math.min(index, 8) * 24}ms` }}
                className={cn(
                  "-mx-1 flex items-start justify-between gap-3 rounded-md px-1 py-2",
                  "animate-in fade-in-0 slide-in-from-bottom-1 fill-mode-backwards duration-200",
                  "transition-colors hover:bg-muted/40",
                  deleting && pendingDelete?.id === entry.id
                    ? "animate-out fade-out-0 slide-out-to-left-1 duration-150"
                    : "",
                )}
              >
                <div className="min-w-0 flex-1">
                  <p className="line-clamp-2 whitespace-pre-wrap break-words text-[13px] leading-5 text-foreground [overflow-wrap:anywhere]">
                    {entry.content}
                  </p>
                  <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                    <span>{entry.target === "user" ? "用户画像" : "工作记忆"}</span>
                    <span aria-hidden>·</span>
                    <span className={cn("rounded px-1 py-0.5 text-[10px]", importance.className)}>
                      {importance.label}
                    </span>
                    {entry.branches.length > 0 ? (
                      <>
                        <span aria-hidden>·</span>
                        <span className="truncate">分支 {entry.branches.join(", ")}</span>
                      </>
                    ) : null}
                  </div>
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`编辑：${entry.content.slice(0, 20)}`}
                  className="h-7 shrink-0 px-1.5 text-muted-foreground opacity-0 transition-opacity duration-150 focus-visible:opacity-100 group-hover:opacity-100 hover:text-foreground"
                  onClick={() => openEdit(entry)}
                >
                  <Pencil className="h-3.5 w-3.5" aria-hidden />
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`删除：${entry.content.slice(0, 20)}`}
                  className="h-7 shrink-0 px-1.5 text-muted-foreground opacity-0 transition-opacity duration-150 focus-visible:opacity-100 group-hover:opacity-100 hover:text-destructive [li:hover_&]:opacity-100"
                  onClick={() => setPendingDelete(entry)}
                >
                  <Trash2 className="h-3.5 w-3.5" aria-hidden />
                </Button>
              </li>
            );
          })}
        </ul>
      )}

      <AddRuntimeMemoryDialog
        open={dialogOpen}
        defaultTarget={dialogTarget}
        saving={saving}
        error={error}
        onOpenChange={(next) => {
          if (!next) setError(null);
          setDialogOpen(next);
        }}
        initial={
          editing
            ? {
                content: editing.content,
                importance: editing.importance,
                branches: editing.branches,
              }
            : null
        }
        onSubmit={(draft) => void add(draft)}
      />

      <AlertDialog
        open={pendingDelete !== null}
        onOpenChange={(next) => {
          if (!next) setPendingDelete(null);
        }}
      >
        <AlertDialogContent className="max-w-md gap-3">
          <AlertDialogHeader>
            <AlertDialogTitle className="text-[15px]">删除这条运行时记忆？</AlertDialogTitle>
            <AlertDialogDescription className="text-[12px] text-muted-foreground">
              删除后本轮及后续对话不再加载它，操作不可撤销。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <p className="line-clamp-3 rounded-md bg-muted/50 px-2.5 py-2 text-[12px] leading-5 text-foreground">
            {pendingDelete?.content}
          </p>
          <AlertDialogFooter>
            <AlertDialogCancel asChild>
              <Button type="button" variant="outline" size="sm" disabled={deleting}>
                取消
              </Button>
            </AlertDialogCancel>
            <AlertDialogAction asChild>
              <Button
                type="button"
                size="sm"
                variant="destructive"
                disabled={deleting}
                onClick={(event) => {
                  event.preventDefault();
                  void confirmDelete();
                }}
              >
                {deleting ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" aria-hidden /> : null}
                删除
              </Button>
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
