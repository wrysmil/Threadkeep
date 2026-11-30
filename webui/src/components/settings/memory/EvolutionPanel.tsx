import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Check, Loader2, Sparkles, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  acceptReviewSuggestion,
  listReviewSuggestions,
  rejectReviewSuggestion,
  runMemoryReview,
} from "@/lib/api";
import type { ReviewSuggestionPayload } from "@/lib/types";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";

const FIELD_CLASS = cn(
  "border-border/45 bg-settings-surface transition-colors hover:border-border/70 focus-visible:bg-background",
);

const TARGET_LABEL: Record<string, string> = {
  hot_memory: "热记忆",
  document: "项目档案",
  space: "记忆空间",
};

function Chip({ children, muted = false }: { children: ReactNode; muted?: boolean }) {
  return (
    <span
      className={
        "inline-flex shrink-0 items-center rounded-full border px-1.5 py-0.5 text-[10px] leading-none " +
        (muted
          ? "border-border/50 bg-muted/40 text-muted-foreground"
          : "border-primary/30 bg-primary/[0.08] text-primary")
      }
    >
      {children}
    </span>
  );
}

export function EvolutionPanel() {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const { client, token } = useClient();
  const [suggestions, setSuggestions] = useState<ReviewSuggestionPayload[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [decision, setDecision] = useState("");
  const [correction, setCorrection] = useState("");
  const [running, setRunning] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await listReviewSuggestions(token, { status: "pending" });
      setSuggestions(result.suggestions);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  const run = async () => {
    if (running) return;
    const decisions = decision
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
    const corrections = correction
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
    setRunning(true);
    setError(null);
    try {
      await runMemoryReview(client, { evidence: { decisions, corrections } });
      setDecision("");
      setCorrection("");
      notifySaved();
      await load();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setRunning(false);
    }
  };

  const accept = async (suggestion: ReviewSuggestionPayload) => {
    setBusyId(suggestion.id);
    setError(null);
    try {
      await acceptReviewSuggestion(client, suggestion.id);
      notifySaved();
      await load();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setBusyId(null);
    }
  };

  const reject = async (suggestion: ReviewSuggestionPayload) => {
    setBusyId(suggestion.id);
    setError(null);
    try {
      await rejectReviewSuggestion(client, suggestion.id, "");
      notifySaved();
      await load();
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
      <div className="rounded-lg border border-border/45 bg-settings-surface p-3">
        <div className="mb-1 flex items-center gap-2 text-sm font-medium">
          <Sparkles className="h-4 w-4" />
          {tx("settings.memory.evolution.runTitle", "复盘本轮对话")}
        </div>
        <p className="mb-2 text-xs text-muted-foreground">
          {tx(
            "settings.memory.evolution.runHint",
            "复盘只生成建议，不会直接改写热记忆或档案；确认后才会落库。",
          )}
        </p>
        <div className="flex flex-col gap-2">
          <Textarea
            aria-label={tx("settings.memory.evolution.decisions", "本轮决策")}
            placeholder={tx("settings.memory.evolution.decisionsPlaceholder", "一行一条：本轮做出的决定")}
            rows={2}
            value={decision}
            onChange={(event) => setDecision(event.target.value)}
            className={FIELD_CLASS}
          />
          <Textarea
            aria-label={tx("settings.memory.evolution.corrections", "本轮纠正")}
            placeholder={tx("settings.memory.evolution.correctionsPlaceholder", "一行一条：用户纠正过的地方")}
            rows={2}
            value={correction}
            onChange={(event) => setCorrection(event.target.value)}
            className={FIELD_CLASS}
          />
          <div className="flex justify-end">
            <Button
              size="sm"
              disabled={running || (!decision.trim() && !correction.trim())}
              onClick={() => void run()}
            >
              {running ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
              {tx("settings.memory.evolution.run", "生成建议")}
            </Button>
          </div>
        </div>
      </div>

      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}

      {loading ? (
        <p className="flex items-center gap-2 text-xs text-muted-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          {tx("settings.memory.evolution.loading", "加载中…")}
        </p>
      ) : suggestions.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          {tx("settings.memory.evolution.empty", "没有待审阅的建议。")}
        </p>
      ) : (
        <ul className="flex flex-col gap-1.5" data-testid="review-suggestions">
          {suggestions.map((suggestion) => (
            <li
              key={suggestion.id}
              className="rounded-md border border-border/40 px-3 py-2"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-sm font-medium">{suggestion.title}</span>
                    <Chip>
                      {TARGET_LABEL[suggestion.target_kind] ?? suggestion.target_kind}
                    </Chip>
                    <Chip muted>
                      {t("settings.memory.evolution.confidence", {
                        defaultValue: "置信度 {{value}}",
                        value: suggestion.confidence.toFixed(2),
                      })}
                    </Chip>
                  </div>
                  <p className="mt-1 whitespace-pre-wrap text-xs text-muted-foreground">
                    {suggestion.content}
                  </p>
                  {suggestion.rationale ? (
                    <p className="mt-1 text-xs text-muted-foreground/80">
                      {suggestion.rationale}
                    </p>
                  ) : null}
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={tx("settings.memory.evolution.accept", "采纳建议")}
                    disabled={busyId === suggestion.id}
                    onClick={() => void accept(suggestion)}
                  >
                    <Check className="h-4 w-4" />
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={tx("settings.memory.evolution.reject", "拒绝建议")}
                    disabled={busyId === suggestion.id}
                    onClick={() => void reject(suggestion)}
                  >
                    <X className="h-4 w-4" />
                  </Button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
