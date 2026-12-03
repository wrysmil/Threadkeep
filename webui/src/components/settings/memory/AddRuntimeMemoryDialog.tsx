import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import type { RuntimeMemoryImportance, RuntimeMemoryTarget } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface RuntimeMemoryDraft {
  target: RuntimeMemoryTarget;
  content: string;
  importance: RuntimeMemoryImportance;
  branches: string[];
}

const TARGET_OPTIONS: Array<{ value: RuntimeMemoryTarget; label: string }> = [
  { value: "user", label: "用户画像" },
  { value: "memory", label: "工作记忆" },
];

const IMPORTANCE_OPTIONS: Array<{ value: RuntimeMemoryImportance; label: string }> = [
  { value: "normal", label: "普通" },
  { value: "critical", label: "关键" },
  { value: "low", label: "低" },
];

const fieldClassName =
  "h-8 rounded-md border border-input bg-background px-2 text-[12px] text-foreground " +
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring " +
  "disabled:cursor-not-allowed disabled:opacity-60";

function parseBranches(value: string): string[] {
  return [...new Set(value.split(/[,，\s]+/).map((part) => part.trim()).filter(Boolean))];
}

/** 「添加运行时记忆」对话框：保存位置、重要性、适用分支一次填完。 */
export function AddRuntimeMemoryDialog({
  open,
  defaultTarget,
  saving,
  error,
  onOpenChange,
  onSubmit,
  initial,
}: {
  open: boolean;
  defaultTarget: RuntimeMemoryTarget;
  saving: boolean;
  error: string | null;
  onOpenChange: (open: boolean) => void;
  onSubmit: (draft: RuntimeMemoryDraft) => void;
  /** 编辑已有条目时带入原值；为空表示新建。 */
  initial?: {
    content: string;
    importance: RuntimeMemoryImportance;
    branches: string[];
  } | null;
}) {
  const [target, setTarget] = useState<RuntimeMemoryTarget>(defaultTarget);
  const [content, setContent] = useState("");
  const [importance, setImportance] = useState<RuntimeMemoryImportance>("normal");
  const [branches, setBranches] = useState("");

  // 每次打开都从干净状态开始，避免上一次的残稿混进新条目；
  // 编辑时改为带入原条目，保存走 replace。
  useEffect(() => {
    if (!open) return;
    setTarget(defaultTarget);
    setContent(initial?.content ?? "");
    setImportance(initial?.importance ?? "normal");
    setBranches((initial?.branches ?? []).join(", "));
  }, [open, defaultTarget, initial]);

  const canSubmit = content.trim().length > 0 && !saving;

  const submit = () => {
    if (!canSubmit) return;
    onSubmit({
      target,
      content: content.trim(),
      importance,
      branches: target === "memory" ? parseBranches(branches) : [],
    });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl gap-3 p-0">
        <DialogHeader className="space-y-1 px-6 pt-5">
          <DialogTitle className="text-[15px]">
            {initial ? "编辑运行时记忆" : "添加运行时记忆"}
          </DialogTitle>
          <DialogDescription className="text-[12px] text-muted-foreground">
            {initial
              ? "修改会替换原条目，保存后立即生效。"
              : "常驻每轮对话；长篇背景请存入记忆空间。"}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-2 px-6">
          <Textarea
            aria-label="新条目内容"
            autoFocus
            value={content}
            onChange={(event) => setContent(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
              if (!event.metaKey && !event.ctrlKey) return;
              event.preventDefault();
              submit();
            }}
            placeholder="输入简短、独立的事实或偏好…"
            className="min-h-[104px] resize-none text-[13px] leading-5"
          />
          {error ? (
            <p role="alert" className="text-[12px] text-destructive">
              {error}
            </p>
          ) : null}
        </div>

        <div
          className={cn(
            "grid gap-2.5 px-6 pb-1",
            target === "memory" ? "sm:grid-cols-3" : "sm:grid-cols-2",
          )}
        >
          <label className="flex flex-col gap-1">
            <span className="text-[11px] text-muted-foreground">保存到</span>
            <select
              aria-label="保存到"
              value={target}
              onChange={(event) => setTarget(event.target.value as RuntimeMemoryTarget)}
              className={cn(fieldClassName, "transition-colors duration-150")}
            >
              {TARGET_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[11px] text-muted-foreground">重要性</span>
            <select
              aria-label="重要性"
              value={importance}
              onChange={(event) =>
                setImportance(event.target.value as RuntimeMemoryImportance)
              }
              className={cn(fieldClassName, "transition-colors duration-150")}
            >
              {IMPORTANCE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          {target === "memory" ? (
            <label className="flex flex-col gap-1">
              <span className="text-[11px] text-muted-foreground">适用分支</span>
              <input
                aria-label="适用分支"
                value={branches}
                onChange={(event) => setBranches(event.target.value)}
                placeholder="main, dev（留空不限）"
                className={cn(fieldClassName, "transition-colors duration-150")}
              />
            </label>
          ) : null}
        </div>

        <DialogFooter className="gap-2 border-t border-border/60 px-6 py-3">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => onOpenChange(false)}
            disabled={saving}
          >
            取消
          </Button>
          <Button type="button" size="sm" onClick={submit} disabled={!canSubmit}>
            {saving ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" aria-hidden /> : null}
            {initial ? "保存" : "添加"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
