import { useEffect, useState } from "react";
import { Brain, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { formControlFocusClassName } from "@/components/ui/form-control";
import { Textarea } from "@/components/ui/textarea";
import { createMemory, createProjectDocument, listMemorySpaces } from "@/lib/api";
import type { MemorySpacePayload } from "@/lib/types";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";

const CANDIDATE_LIMIT = 2000;

type SaveTarget = "hot" | "space" | "document";

type SavedReceipt =
  | { kind: "memory"; id: string; label: string }
  | { kind: "document"; id: string; title: string };

export function SaveMemoryDialog({
  candidate,
  onClose,
  sourceMessageId,
  sourceTurnId,
}: {
  candidate: string;
  onClose: () => void;
  sourceMessageId?: string;
  sourceTurnId?: string;
}) {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const { client, token } = useClient();
  const [content, setContent] = useState(candidate.trim().slice(0, CANDIDATE_LIMIT));
  const [target, setTarget] = useState<SaveTarget>("space");
  const [spaces, setSpaces] = useState<MemorySpacePayload[]>([]);
  const [space, setSpace] = useState("");
  const [documentTitle, setDocumentTitle] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<SavedReceipt | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    listMemorySpaces(token)
      .then((result) => {
        if (cancelled) return;
        const enabled = result.spaces.filter((item) => item.enabled);
        setSpaces(enabled);
        setSpace(
          enabled.some((item) => item.id === result.default_space_id)
            ? result.default_space_id
            : enabled[0]?.id ?? "",
        );
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  const sourceMetadata = {
    ...(sourceMessageId ? { source_message_id: sourceMessageId } : {}),
    ...(sourceTurnId ? { source_turn_id: sourceTurnId } : {}),
  };

  const save = async () => {
    const clean = content.trim();
    if (!clean || saving) return;
    if (target === "document" && !documentTitle.trim()) {
      setError(tx("thread.saveMemory.titleRequired", "请填写档案标题"));
      return;
    }
    setSaving(true);
    setError(null);
    try {
      if (target === "document") {
        const result = await createProjectDocument(client, {
          title: documentTitle.trim(),
          body: clean,
        });
        setSaved({
          kind: "document",
          id: result.document.id,
          title: result.document.title,
        });
      } else {
        const result = await createMemory(client, {
          content: clean,
          type: "fact",
          ...(target === "space" && space ? { space } : {}),
          ...(Object.keys(sourceMetadata).length > 0 ? { metadata: sourceMetadata } : {}),
        });
        const label =
          target === "hot"
            ? tx("thread.saveMemory.targetHot", "热记忆")
            : spaces.find((item) => item.id === result.memory.space_id)?.name ?? "默认空间";
        setSaved({ kind: "memory", id: result.memory.id, label });
      }
      notifySaved();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setSaving(false);
    }
  };

  const canSave =
    !!content.trim()
    && !saving
    && !loading
    && (target !== "document" || !!documentTitle.trim());

  return (
    <Dialog open onOpenChange={(open) => (!open && !saving ? onClose() : undefined)}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Brain className="h-4 w-4" aria-hidden />
            {tx("thread.saveMemory.title", "保存为记忆")}
          </DialogTitle>
          <DialogDescription>
            {tx(
              "thread.saveMemory.description",
              "确认要长期记住的内容，并选择它归属的目标。",
            )}
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-3">
          <label className="grid gap-1.5 text-[12.5px] font-medium text-muted-foreground">
            {tx("thread.saveMemory.target", "保存到")}
            <select
              aria-label={tx("thread.saveMemory.target", "保存到")}
              value={target}
              disabled={saving || saved !== null}
              onChange={(event) => setTarget(event.target.value as SaveTarget)}
              className={cn(
                "h-9 rounded-control border border-input bg-background px-2 text-[13px] text-foreground",
                formControlFocusClassName,
              )}
            >
              <option value="hot">{tx("thread.saveMemory.targetHot", "热记忆")}</option>
              <option value="space">{tx("thread.saveMemory.targetSpace", "记忆空间")}</option>
              <option value="document">{tx("thread.saveMemory.targetDocument", "项目档案")}</option>
            </select>
          </label>

          {target === "space" ? (
            <label className="grid gap-1.5 text-[12.5px] font-medium text-muted-foreground">
              {tx("thread.saveMemory.space", "记忆空间")}
              <select
                aria-label={tx("thread.saveMemory.space", "记忆空间")}
                value={space}
                disabled={loading || saving || saved !== null}
                onChange={(event) => setSpace(event.target.value)}
                className={cn(
                  "h-9 rounded-control border border-input bg-background px-2 text-[13px] text-foreground",
                  formControlFocusClassName,
                )}
              >
                {loading ? <option value="">{tx("thread.saveMemory.loading", "加载空间…")}</option> : null}
                {!loading && spaces.length === 0 ? (
                  <option value="">{tx("thread.saveMemory.noSpaces", "默认空间")}</option>
                ) : null}
                {spaces.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                    {item.memory_count > 0 ? ` · ${item.memory_count}` : ""}
                  </option>
                ))}
              </select>
            </label>
          ) : null}

          {target === "document" ? (
            <label className="grid gap-1.5 text-[12.5px] font-medium text-muted-foreground">
              {tx("thread.saveMemory.documentTitle", "档案标题")}
              <input
                aria-label={tx("thread.saveMemory.documentTitle", "档案标题")}
                value={documentTitle}
                disabled={saving || saved !== null}
                onChange={(event) => setDocumentTitle(event.target.value.slice(0, 120))}
                placeholder={tx("thread.saveMemory.documentTitlePlaceholder", "给这份档案起个标题")}
                className={cn(
                  "h-9 rounded-control border border-input bg-background px-2 text-[13px] text-foreground",
                  formControlFocusClassName,
                )}
              />
            </label>
          ) : null}

          <label className="grid gap-1.5 text-[12.5px] font-medium text-muted-foreground">
            {tx("thread.saveMemory.content", "记忆内容")}
            <Textarea
              aria-label={tx("thread.saveMemory.content", "记忆内容")}
              rows={6}
              maxLength={CANDIDATE_LIMIT}
              value={content}
              disabled={saving || saved !== null}
              onChange={(event) => setContent(event.target.value)}
              className="bg-background"
            />
          </label>

          {sourceTurnId ? (
            <p className="text-[11px] text-muted-foreground">
              {t("thread.saveMemory.sourceTurn", {
                defaultValue: "来源回合：{{turn}}",
                turn: sourceTurnId.slice(0, 18),
              })}
            </p>
          ) : null}

          {error ? (
            <p role="alert" className="text-[12px] text-destructive">
              {error}
            </p>
          ) : null}

          {saved ? (
            <div
              role="status"
              data-testid="save-memory-receipt"
              className="rounded-lg border border-border/60 bg-muted/40 px-3 py-2 text-[12px] leading-5 text-muted-foreground"
            >
              {saved.kind === "document"
                ? t("thread.saveMemory.savedDocument", {
                    defaultValue: "已保存到项目档案「{{title}}」，记录 {{id}}。",
                    title: saved.title,
                    id: saved.id.slice(0, 8),
                  })
                : t("thread.saveMemory.saved", {
                    defaultValue: "已保存到「{{space}}」，记录 {{id}}。",
                    space: saved.label,
                    id: saved.id.slice(0, 8),
                  })}
            </div>
          ) : null}
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={onClose} disabled={saving}>
            {saved ? tx("thread.saveMemory.done", "完成") : tx("thread.saveMemory.cancel", "取消")}
          </Button>
          {saved ? null : (
            <Button onClick={() => void save()} disabled={!canSave}>
              {saving ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" aria-hidden /> : null}
              {tx("thread.saveMemory.save", "保存")}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
