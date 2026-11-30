import { useState } from "react";
import { Flame, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { transferMemoryOverflow } from "@/lib/api";
import type { MemoryOverflowResult } from "@/lib/types";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { useClient } from "@/providers/ClientProvider";

/**
 * 「热记忆」页签：说明每轮注入的投影边界，并提供手动超容转存入口。
 * 完整的空间与条目管理在「记忆空间」页签。
 */
export function HotMemoryPanel({ onOpenSpaces }: { onOpenSpaces: () => void }) {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const { client } = useClient();
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<MemoryOverflowResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const transfer = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    setReport(null);
    try {
      const result = await transferMemoryOverflow(client);
      setReport(result);
      if (result.status === "ok") notifySaved();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section data-testid="hot-memory-panel" className="space-y-3">
      <div className="rounded-lg border border-border/45 bg-settings-surface p-3">
        <h3 className="flex items-center gap-2 text-[13px] font-medium text-foreground">
          <Flame className="h-4 w-4 text-primary" aria-hidden />
          {tx("settings.memory.hot.title", "热记忆")}
        </h3>
        <p className="mt-1 text-[12px] leading-5 text-muted-foreground">
          {tx(
            "settings.memory.hot.description",
            "热记忆是每轮对话都会注入的 MEMORY.md / USER.md 内容，受字符预算约束。超出预算的条目可以转入记忆空间，之后只经召回进入上下文。",
          )}
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" disabled={busy} onClick={() => void transfer()}>
            {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" aria-hidden /> : null}
            {tx("settings.memory.hot.transfer", "立即整理热记忆")}
          </Button>
          <Button size="sm" variant="outline" onClick={onOpenSpaces}>
            {tx("settings.memory.hot.openSpaces", "打开记忆空间")}
          </Button>
        </div>
        {report ? (
          <p
            role="status"
            data-testid="hot-memory-receipt"
            className="mt-2 text-[12px] text-muted-foreground"
          >
            {report.status === "ok"
              ? t("settings.memory.hot.done", {
                  defaultValue: "已转入「{{space}}」{{count}} 条，预算 {{budget}} 字符。",
                  space: report.space_name || tx("settings.memory.hot.defaultSpace", "默认空间"),
                  count: report.receipts.length,
                  budget: report.budget_chars,
                })
              : tx("settings.memory.hot.noop", "热记忆没有超出字符预算，无需整理。")}
          </p>
        ) : null}
        {error ? (
          <p role="alert" className="mt-2 text-[12px] text-destructive">
            {error}
          </p>
        ) : null}
      </div>
    </section>
  );
}
