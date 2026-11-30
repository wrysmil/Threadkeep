import { useCallback, useEffect, useState } from "react";
import { Check, Loader2, Pencil, Plus, Power, Sparkles, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  createMemorySpace,
  listMemorySpaces,
  transferMemoryOverflow,
  updateMemorySpace,
} from "@/lib/api";
import type { MemoryOverflowResult, MemorySpacePayload } from "@/lib/types";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";
import { SpaceMergePanel } from "./SpaceMergePanel";

const FIELD_CLASS = cn(
  "border-border/45 bg-settings-surface transition-colors hover:border-border/70 focus-visible:bg-background",
);

export function MemorySpacesPanel() {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const { client, token } = useClient();
  const [spaces, setSpaces] = useState<MemorySpacePayload[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [creating, setCreating] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingName, setEditingName] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [transferring, setTransferring] = useState(false);
  const [overflow, setOverflow] = useState<MemoryOverflowResult | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await listMemorySpaces(token);
      setSpaces(result.spaces);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  const create = async () => {
    const clean = name.trim();
    if (!clean || creating) return;
    setCreating(true);
    setError(null);
    try {
      await createMemorySpace(client, {
        name: clean,
        ...(description.trim() ? { description: description.trim() } : {}),
      });
      setName("");
      setDescription("");
      notifySaved();
      await load();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setCreating(false);
    }
  };

  const rename = async (space: MemorySpacePayload) => {
    const clean = editingName.trim();
    if (!clean || clean === space.name) {
      setEditingId(null);
      return;
    }
    setBusyId(space.id);
    setError(null);
    try {
      const result = await updateMemorySpace(client, space.id, { name: clean });
      setSpaces((items) => items.map((item) => (item.id === space.id ? result.space : item)));
      setEditingId(null);
      notifySaved();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setBusyId(null);
    }
  };

  const transferOverflow = async () => {
    if (transferring) return;
    setTransferring(true);
    setError(null);
    setOverflow(null);
    try {
      const result = await transferMemoryOverflow(client);
      setOverflow(result);
      if (result.status === "ok") {
        notifySaved();
        await load();
      }
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setTransferring(false);
    }
  };

  const toggle = async (space: MemorySpacePayload) => {
    setBusyId(space.id);
    setError(null);
    try {
      const result = await updateMemorySpace(client, space.id, { enabled: !space.enabled });
      setSpaces((items) => items.map((item) => (item.id === space.id ? result.space : item)));
      notifySaved();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <section className="rounded-xl border border-border/55 bg-settings-surface p-3">
        <h3 className="text-[13px] font-medium text-foreground">
          {tx("settings.memory.spaces.newTitle", "新建记忆空间")}
        </h3>
        <p className="mt-1 text-[12px] leading-5 text-muted-foreground">
          {tx(
            "settings.memory.spaces.newHint",
            "热记忆超出预算时，会把仍有长期价值的条目转入空间；空间也是联合召回的检索范围。",
          )}
        </p>
        <div className="mt-2.5 flex flex-col gap-2">
          <Input
            aria-label={tx("settings.memory.spaces.name", "空间名称")}
            value={name}
            maxLength={60}
            onChange={(event) => setName(event.target.value)}
            placeholder={tx("settings.memory.spaces.namePlaceholder", "例如：项目复盘")}
            className={cn(FIELD_CLASS, "bg-background")}
          />
          <Textarea
            aria-label={tx("settings.memory.spaces.description", "空间说明")}
            rows={2}
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder={tx("settings.memory.spaces.descriptionPlaceholder", "这个空间收录什么（可选）")}
            className={cn(FIELD_CLASS, "bg-background")}
          />
          <div className="flex justify-end">
            <Button size="sm" onClick={() => void create()} disabled={!name.trim() || creating}>
              {creating ? (
                <Loader2 className="mr-1.5 h-4 w-4 animate-spin" aria-hidden />
              ) : (
                <Plus className="mr-1.5 h-4 w-4" aria-hidden />
              )}
              {tx("settings.memory.spaces.create", "创建空间")}
            </Button>
          </div>
        </div>
      </section>

      <section className="rounded-xl border border-border/55 bg-settings-surface p-3">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="text-[13px] font-medium text-foreground">
              {tx("settings.memory.spaces.overflowTitle", "整理热记忆")}
            </h3>
            <p className="mt-1 text-[12px] leading-5 text-muted-foreground">
              {tx(
                "settings.memory.spaces.overflowHint",
                "热记忆写满后，把投影装不下的条目转进默认空间；条目不会被删除，仍可检索。",
              )}
            </p>
          </div>
          <Button
            size="sm"
            variant="outline"
            onClick={() => void transferOverflow()}
            disabled={transferring}
          >
            {transferring ? (
              <Loader2 className="mr-1.5 h-4 w-4 animate-spin" aria-hidden />
            ) : (
              <Sparkles className="mr-1.5 h-4 w-4" aria-hidden />
            )}
            {tx("settings.memory.spaces.overflowAction", "立即整理")}
          </Button>
        </div>
        {overflow && (
          <p
            role="status"
            data-testid="memory-overflow-receipt"
            className="mt-2 text-[12px] text-muted-foreground"
          >
            {overflow.status === "noop"
              ? tx("settings.memory.spaces.overflowNoop", "热记忆没有超出预算，无需整理。")
              : t("settings.memory.spaces.overflowDone", {
                  defaultValue: "已把 {{count}} 条记忆转入「{{space}}」。",
                  count: overflow.receipts.length,
                  space: overflow.space_name,
                })}
          </p>
        )}
      </section>

      <SpaceMergePanel spaces={spaces} onMerged={load} />

      {error && (
        <p role="alert" className="text-[12px] text-destructive">
          {error}
        </p>
      )}

      {loading ? (
        <p className="flex items-center gap-2 text-[12px] text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {tx("settings.memory.spaces.loading", "加载空间…")}
        </p>
      ) : spaces.length === 0 ? (
        <p className="text-[12px] text-muted-foreground">
          {tx("settings.memory.spaces.empty", "还没有记忆空间。")}
        </p>
      ) : (
        <ul className="divide-y divide-border/55" aria-label={tx("settings.memory.spaces.list", "记忆空间列表")}>
          {spaces.map((space) => (
            <li key={space.id} className="flex flex-col gap-1.5 py-2.5">
              <div className="flex items-center gap-2">
                {editingId === space.id ? (
                  <>
                    <Input
                      aria-label={tx("settings.memory.spaces.rename", "重命名空间")}
                      value={editingName}
                      maxLength={60}
                      autoFocus
                      onChange={(event) => setEditingName(event.target.value)}
                      className={cn(FIELD_CLASS, "h-8 max-w-[220px] bg-background")}
                    />
                    <button
                      type="button"
                      aria-label={tx("settings.memory.spaces.confirmRename", "确认重命名")}
                      onClick={() => void rename(space)}
                      disabled={busyId === space.id}
                      className="inline-flex h-7 w-7 items-center justify-center rounded-full hover:bg-muted/60"
                    >
                      <Check className="h-3.5 w-3.5" aria-hidden />
                    </button>
                    <button
                      type="button"
                      aria-label={tx("settings.memory.spaces.cancelRename", "取消重命名")}
                      onClick={() => setEditingId(null)}
                      className="inline-flex h-7 w-7 items-center justify-center rounded-full hover:bg-muted/60"
                    >
                      <X className="h-3.5 w-3.5" aria-hidden />
                    </button>
                  </>
                ) : (
                  <>
                    <span className="text-[13px] font-medium text-foreground">{space.name}</span>
                    {space.is_default && (
                      <span className="rounded bg-muted/60 px-1.5 text-[11px] text-muted-foreground">
                        {tx("settings.memory.spaces.default", "默认")}
                      </span>
                    )}
                    {!space.enabled && (
                      <span className="text-[11px] text-amber-700 dark:text-amber-400">
                        {tx("settings.memory.spaces.disabled", "已停用")}
                      </span>
                    )}
                    <span className="text-[11px] text-muted-foreground">
                      {t("settings.memory.spaces.count", {
                        defaultValue: "{{count}} 条记忆",
                        count: space.memory_count,
                      })}
                    </span>
                    <div className="ml-auto flex items-center gap-1">
                      <button
                        type="button"
                        aria-label={tx("settings.memory.spaces.rename", "重命名空间")}
                        onClick={() => {
                          setEditingId(space.id);
                          setEditingName(space.name);
                        }}
                        className="inline-flex h-7 w-7 items-center justify-center rounded-full hover:bg-muted/60"
                      >
                        <Pencil className="h-3.5 w-3.5" aria-hidden />
                      </button>
                      <button
                        type="button"
                        aria-label={
                          space.enabled
                            ? tx("settings.memory.spaces.disable", "停用空间")
                            : tx("settings.memory.spaces.enable", "启用空间")
                        }
                        onClick={() => void toggle(space)}
                        disabled={busyId === space.id || space.is_default}
                        className="inline-flex h-7 w-7 items-center justify-center rounded-full hover:bg-muted/60 disabled:opacity-40"
                      >
                        {busyId === space.id ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                        ) : (
                          <Power className="h-3.5 w-3.5" aria-hidden />
                        )}
                      </button>
                    </div>
                  </>
                )}
              </div>
              {space.description && (
                <p className="text-[12px] leading-5 text-muted-foreground">{space.description}</p>
              )}
            </li>
          ))}
        </ul>
      )}
      <p className="text-[11px] leading-5 text-muted-foreground">
        {tx(
          "settings.memory.spaces.footer",
          "停用空间只会停止新写入和召回，已存记忆不会被删除。",
        )}
      </p>
    </div>
  );
}
