import { useCallback, useEffect, useState } from "react";
import { ArrowRightLeft, Loader2, RotateCcw } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import {
  listMemoryMergeRuns,
  mergeMemorySpaces,
  revertMemoryMerge,
} from "@/lib/api";
import type {
  MemoryMergePayload,
  MemoryMergeRunPayload,
  MemorySpacePayload,
} from "@/lib/types";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";

const SELECT_CLASS = cn(
  "h-8 rounded-md border border-border/45 bg-background px-2 text-[12px] text-foreground",
);

export function SpaceMergePanel({
  spaces,
  onMerged,
}: {
  spaces: MemorySpacePayload[];
  onMerged?: () => void | Promise<void>;
}) {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const { client, token } = useClient();
  const [sourceId, setSourceId] = useState("");
  const [targetId, setTargetId] = useState("");
  const [preview, setPreview] = useState<MemoryMergePayload | null>(null);
  const [previewKey, setPreviewKey] = useState("");
  const [revertReceipt, setRevertReceipt] = useState<{
    removed: number;
    conflicts: number;
  } | null>(null);
  const [runs, setRuns] = useState<MemoryMergeRunPayload[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadRuns = useCallback(async () => {
    try {
      const result = await listMemoryMergeRuns(token);
      setRuns(result.runs);
    } catch {
      // 历史加载失败不阻塞合并本身，保持页面可用。
      setRuns([]);
    }
  }, [token]);

  useEffect(() => {
    void loadRuns();
  }, [loadRuns]);

  const enabledSpaces = spaces.filter((space) => space.enabled);
  const currentKey = sourceId && targetId ? `${sourceId}>${targetId}` : "";
  const canMerge = Boolean(currentKey && sourceId !== targetId && !busy);
  const previewReady = Boolean(
    preview
    && preview.dry_run
    && previewKey === currentKey
    && currentKey,
  );

  const run = async (dryRun: boolean) => {
    if (!canMerge) return;
    setBusy(true);
    setError(null);
    const runKey = currentKey;
    try {
      const merge = await mergeMemorySpaces(client, {
        source: sourceId,
        target: targetId,
        dryRun,
      });
      setPreview(merge);
      setPreviewKey(dryRun ? runKey : "");
      if (!dryRun) {
        notifySaved();
        await loadRuns();
        await onMerged?.();
      }
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setBusy(false);
    }
  };

  const revert = async (runId: string) => {
    setBusy(true);
    setError(null);
    setRevertReceipt(null);
    try {
      const result = await revertMemoryMerge(client, runId);
      setRevertReceipt({ removed: result.removed, conflicts: result.conflicts ?? 0 });
      notifySaved();
      await loadRuns();
      await onMerged?.();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="rounded-xl border border-border/55 bg-settings-surface p-3">
      <h3 className="text-[13px] font-medium text-foreground">
        {tx("settings.memory.spaces.mergeTitle", "合并记忆空间")}
      </h3>
      <p className="mt-1 text-[12px] leading-5 text-muted-foreground">
        {tx(
          "settings.memory.spaces.mergeHint",
          "把源空间的记忆复制到目标空间。源空间的记忆不会被删除，重复内容会自动跳过；合并记录可以撤销。",
        )}
      </p>

      <div className="mt-2.5 flex flex-wrap items-center gap-2">
        <select
          aria-label={tx("settings.memory.spaces.mergeSource", "源空间")}
          value={sourceId}
          onChange={(event) => {
            setSourceId(event.target.value);
            setPreview(null);
            setPreviewKey("");
            setRevertReceipt(null);
          }}
          className={SELECT_CLASS}
        >
          <option value="">{tx("settings.memory.spaces.mergeSourcePlaceholder", "选择源空间")}</option>
          {enabledSpaces.map((space) => (
            <option key={space.id} value={space.id}>
              {space.name}
            </option>
          ))}
        </select>
        <ArrowRightLeft className="h-3.5 w-3.5 text-muted-foreground" aria-hidden />
        <select
          aria-label={tx("settings.memory.spaces.mergeTarget", "目标空间")}
          value={targetId}
          onChange={(event) => {
            setTargetId(event.target.value);
            setPreview(null);
            setPreviewKey("");
            setRevertReceipt(null);
          }}
          className={SELECT_CLASS}
        >
          <option value="">{tx("settings.memory.spaces.mergeTargetPlaceholder", "选择目标空间")}</option>
          {enabledSpaces.map((space) => (
            <option key={space.id} value={space.id}>
              {space.name}
            </option>
          ))}
        </select>
        <Button size="sm" variant="outline" onClick={() => void run(true)} disabled={!canMerge}>
          {busy ? (
            <Loader2 className="mr-1.5 h-4 w-4 animate-spin" aria-hidden />
          ) : null}
          {tx("settings.memory.spaces.mergePreview", "预览")}
        </Button>
        <Button size="sm" onClick={() => void run(false)} disabled={!canMerge || !previewReady}>
          {tx("settings.memory.spaces.mergeRun", "执行合并")}
        </Button>
      </div>
      {canMerge && !previewReady ? (
        <p className="mt-2 text-[12px] text-muted-foreground">
          {tx(
            "settings.memory.spaces.mergePreviewRequired",
            "请先预览当前源空间与目标空间，再执行合并。",
          )}
        </p>
      ) : null}

      {preview && (
        <p
          role="status"
          data-testid="memory-merge-receipt"
          className="mt-2 text-[12px] text-muted-foreground"
        >
          {preview.dry_run
            ? t("settings.memory.spaces.mergePreviewResult", {
                defaultValue: "预览：「{{source}}」→「{{target}}」，可新增 {{created}} 条，跳过重复 {{deduped}} 条。",
                source: preview.source_space_name,
                target: preview.target_space_name,
                created: preview.created_count,
                deduped: preview.deduped_count,
              })
            : t("settings.memory.spaces.mergeDoneResult", {
                defaultValue: "已把 {{created}} 条记忆从「{{source}}」合并到「{{target}}」，跳过重复 {{deduped}} 条。",
                source: preview.source_space_name,
                target: preview.target_space_name,
                created: preview.created_count,
                deduped: preview.deduped_count,
              })}
        </p>
      )}

      {revertReceipt && (
        <p
          role="status"
          data-testid="memory-merge-revert-receipt"
          className="mt-2 text-[12px] text-muted-foreground"
        >
          {revertReceipt.conflicts
            ? `已撤销 ${revertReceipt.removed} 条；${revertReceipt.conflicts} 条副本被修改过，已保留。`
            : `已撤销 ${revertReceipt.removed} 条副本。`}
        </p>
      )}

      {runs.length > 0 && (
        <ul
          className="mt-2.5 divide-y divide-border/55"
          aria-label={tx("settings.memory.spaces.mergeHistory", "合并记录")}
        >
          {runs.map((item) => {
            const source = spaces.find((space) => space.id === item.source_space_id);
            const target = spaces.find((space) => space.id === item.target_space_id);
            return (
              <li key={item.id} className="flex items-center gap-2 py-2 text-[12px]">
                <span className="text-foreground">
                  {source?.name ?? item.source_space_id} → {target?.name ?? item.target_space_id}
                </span>
                <span className="text-muted-foreground">
                  {t("settings.memory.spaces.mergeRunSummary", {
                    defaultValue: "新增 {{created}} · 跳过 {{deduped}}",
                    created: item.totals.created ?? 0,
                    deduped: item.totals.deduped ?? 0,
                  })}
                </span>
                {item.status === "reverted" ? (
                  <span className="text-muted-foreground">
                    {tx("settings.memory.spaces.mergeReverted", "已撤销")}
                  </span>
                ) : (
                  <button
                    type="button"
                    aria-label={tx("settings.memory.spaces.mergeRevert", "撤销合并")}
                    onClick={() => void revert(item.id)}
                    disabled={busy}
                    className="ml-auto inline-flex h-7 items-center gap-1 rounded-full px-2 text-muted-foreground hover:bg-muted/60 disabled:opacity-40"
                  >
                    <RotateCcw className="h-3.5 w-3.5" aria-hidden />
                    {tx("settings.memory.spaces.mergeRevertAction", "撤销")}
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {error && (
        <p role="alert" className="mt-2 text-[12px] text-destructive">
          {error}
        </p>
      )}
    </section>
  );
}
