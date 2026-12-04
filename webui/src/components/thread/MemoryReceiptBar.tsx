import { useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Brain, ChevronRight } from "lucide-react";

import { WorkbenchBadge } from "@/components/workbench/workbench-parts";
import { buildMemoryReceipts, countWrittenReceipts } from "@/lib/memory-receipts";
import type { MemoryReceipt, UIMessage } from "@/lib/types";
import { cn } from "@/lib/utils";

const LAYER_LABEL: Record<MemoryReceipt["layer"], [string, string]> = {
  runtime: ["运行时记忆", "Runtime memory"],
  semantic: ["语义记忆", "Semantic memory"],
  document: ["项目文档", "Project document"],
};

const STATUS_LABEL: Record<MemoryReceipt["status"], [string, string]> = {
  written: ["已写入", "Saved"],
  unchanged: ["已存在", "Already saved"],
  skipped: ["未写入", "Skipped"],
  failed: ["失败", "Failed"],
};

export function MemoryReceiptBar({ messages }: { messages: UIMessage[] }) {
  const { i18n } = useTranslation();
  const zh = i18n.language.startsWith("zh");
  const listId = useId();
  const receipts = useMemo(() => buildMemoryReceipts(messages), [messages]);
  const [open, setOpen] = useState(false);

  if (!receipts.length) return null;

  const written = countWrittenReceipts(receipts);
  const others = receipts.length - written;

  return (
    <div data-testid="memory-receipt-bar" className="mt-2 w-full max-w-[45rem]">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-1.5 rounded px-2 py-1 text-left text-xs text-foreground/60 transition-colors hover:bg-muted/45 hover:text-foreground/65 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <Brain aria-hidden className="h-3.5 w-3.5 shrink-0" />
        <span className="shrink-0 whitespace-nowrap">
          {zh ? "本回合记忆" : "Memory this turn"}
        </span>
        <span className="shrink-0 whitespace-nowrap tabular-nums">
          {zh ? `写入 ${written}` : `${written} written`}
        </span>
        {others > 0 ? (
          <span className="min-w-0 truncate whitespace-nowrap text-[11px] tabular-nums text-foreground/60">
            {zh ? `另有 ${others} 条未写入` : `${others} not written`}
          </span>
        ) : null}
        <span aria-hidden className="ml-auto hidden h-px w-6 shrink-0 bg-border/70 sm:block" />
        <ChevronRight
          aria-hidden
          className={cn(
            "ml-auto h-3.5 w-3.5 shrink-0 transition-transform sm:ml-0",
            open && "rotate-90",
          )}
        />
      </button>
      {open ? (
        <ul id={listId} className="mt-1.5 space-y-1 px-2">
          {receipts.map((item) => (
            <li
              key={item.callId}
              className="flex flex-wrap items-center gap-2 rounded-md bg-muted/25 px-2 py-1 text-xs"
            >
              <WorkbenchBadge>
                <span className="text-foreground/60">
                  {LAYER_LABEL[item.layer]?.[zh ? 0 : 1] ?? item.layer}
                </span>
              </WorkbenchBadge>
              <span className="shrink-0 text-[10px] text-foreground/60">
                {STATUS_LABEL[item.status]?.[zh ? 0 : 1] ?? item.status}
              </span>
              <span
                className={cn(
                  "min-w-0 [overflow-wrap:anywhere]",
                  item.status === "failed"
                    ? "text-destructive dark:text-red-400"
                    : "text-foreground/80",
                )}
              >
                {item.summary}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
