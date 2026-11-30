import { useCallback, useEffect, useState } from "react";
import { History, Loader2, RotateCcw, Save, Sparkles } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  adoptSkill,
  captureSkillVersion,
  listSkillVersions,
  listSkills,
  rollbackSkill,
  runSkillBacktest,
} from "@/lib/api";
import type {
  SkillBacktestHistoryPayload,
  SkillBacktestPayload,
  SkillSummaryPayload,
  SkillVersionPayload,
} from "@/lib/types";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";

const FIELD_CLASS = cn(
  "border-border/45 bg-settings-surface transition-colors hover:border-border/70 focus-visible:bg-background",
);

interface ParsedCase {
  key: string;
  checks: Array<{ text: string; must?: boolean }>;
}

/** 「*文本」为必选项，其余为普通项；每行一条用例。 */
export function parseCaseLines(raw: string): ParsedCase[] {
  const cases: ParsedCase[] = [];
  raw
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
    .forEach((line, index) => {
      const must = line.startsWith("*");
      const text = must ? line.slice(1).trim() : line;
      if (!text) return;
      cases.push({ key: `case-${index + 1}`, checks: [{ text, must }] });
    });
  return cases;
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

const VERDICT_LABEL: Record<string, string> = {
  "not-worse": "不更差，可采纳",
  regressed: "有回归，已阻止采纳",
  unmeasured: "无执行器，未测出结论",
};

export function SkillsPanel() {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const { client, token } = useClient();
  const [skills, setSkills] = useState<SkillSummaryPayload[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string>("");
  const [versions, setVersions] = useState<SkillVersionPayload[]>([]);
  const [candidate, setCandidate] = useState("");
  const [caseLines, setCaseLines] = useState("");
  const [report, setReport] = useState<SkillBacktestPayload | null>(null);
  const [reportCandidate, setReportCandidate] = useState<string | null>(null);
  const [history, setHistory] = useState<SkillBacktestHistoryPayload[]>([]);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!client) return;
    setLoading(true);
    setError(null);
    try {
      const result = await listSkills(token);
      setSkills(result.skills);
      setSelected((current) => current || result.skills[0]?.name || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client, token]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!client || !selected) {
      setVersions([]);
      return;
    }
    let active = true;
    void listSkillVersions(token, selected)
      .then((result) => {
        if (active) setVersions(result.versions);
      })
      .catch(() => {
        if (active) setVersions([]);
      });
    return () => {
      active = false;
    };
  }, [client, selected, token]);

  const handleSnapshot = async () => {
    if (!client || !selected) return;
    setBusy("snapshot");
    try {
      const result = await captureSkillVersion(client, selected);
      setVersions((current) => [result.version, ...current]);
      notifySaved();
      void load();
    } catch (err) {
      notifySaveFailed(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const handleBacktest = async () => {
    if (!client || !selected) return;
    const cases = parseCaseLines(caseLines);
    if (!cases.length) {
      setError(tx("settings.memory.skills.casesRequired", "请先填写至少一条用例"));
      return;
    }
    setBusy("backtest");
    setError(null);
    setReport(null);
    setReportCandidate(null);
    const submittedCandidate = candidate.trim() ? candidate.trim() : null;
    try {
      const result = await runSkillBacktest(client, {
        name: selected,
        cases,
        ...(candidate.trim() ? { candidate } : {}),
      });
      setReport(result.backtest);
      setReportCandidate(submittedCandidate);
      setHistory(result.history);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const canAdopt =
    Boolean(report?.accepted) &&
    Boolean(reportCandidate) &&
    candidate.trim() === reportCandidate;

  const handleAdopt = async () => {
    if (!client || !selected || !canAdopt) return;
    setBusy("adopt");
    try {
      const result = await adoptSkill(client, { name: selected, content: candidate });
      setVersions((current) => [result.version, ...current]);
      notifySaved();
      void load();
    } catch (err) {
      notifySaveFailed(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const handleRollback = async (version: number) => {
    if (!client || !selected) return;
    setBusy(`rollback-${version}`);
    try {
      const result = await rollbackSkill(client, { name: selected, version });
      setVersions((current) => [result.version, ...current]);
      notifySaved();
    } catch (err) {
      notifySaveFailed(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  if (!client) return null;

  return (
    <div className="space-y-4">
      <p className="text-[13px] leading-relaxed text-muted-foreground">
        {tx(
          "settings.memory.skills.hint",
          "技能复盘落在建议里，采纳前用配对回测闸门比较基线与候选：任何一条用例变差都会被阻止。",
        )}
      </p>

      {error ? (
        <p role="alert" className="text-[12px] text-destructive">
          {error}
        </p>
      ) : null}

      {loading ? (
        <p className="flex items-center gap-2 text-[13px] text-muted-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          {tx("settings.memory.loading", "加载中…")}
        </p>
      ) : skills.length === 0 ? (
        <p className="text-[13px] text-muted-foreground">
          {tx("settings.memory.skills.empty", "工作区还没有技能目录（skills/*/SKILL.md）。")}
        </p>
      ) : (
        <>
          <label className="block text-[12px] font-medium text-muted-foreground">
            {tx("settings.memory.skills.skill", "技能")}
            <select
              aria-label={tx("settings.memory.skills.skill", "技能")}
              className={cn("mt-1 w-full rounded-md border px-2 py-1.5 text-[13px] text-foreground", FIELD_CLASS)}
              value={selected}
              onChange={(event) => {
                setSelected(event.target.value);
                setReport(null);
                setReportCandidate(null);
                setHistory([]);
                setCandidate("");
              }}
            >
              {skills.map((skill) => (
                <option key={skill.name} value={skill.name}>
                  {`${skill.name} · v${skill.version}`}
                </option>
              ))}
            </select>
          </label>

          <div className="flex items-center justify-between text-[12px] text-muted-foreground">
            <span>
              {tx("settings.memory.skills.versions", "版本记录")} · {versions.length}
            </span>
            <Button
              size="sm"
              variant="outline"
              disabled={busy !== null}
              onClick={() => void handleSnapshot()}
            >
              <Save className="mr-1 h-3.5 w-3.5" />
              {tx("settings.memory.skills.snapshot", "保存快照")}
            </Button>
          </div>
          <ul className="divide-y divide-border/40 rounded-md border border-border/45">
            {versions.map((version) => (
              <li key={version.id} className="flex items-center justify-between gap-2 px-2 py-1.5 text-[12px]">
                <span className="text-foreground">
                  {`v${version.version}`}
                  {version.adopted_at ? ` · ${tx("settings.memory.skills.adoptedTag", "已采纳")}` : ""}
                </span>
                <span className="truncate text-muted-foreground">{version.note}</span>
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={`${tx("settings.memory.skills.rollback", "回退到该版本")} v${version.version}`}
                  disabled={busy !== null}
                  onClick={() => void handleRollback(version.version)}
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </Button>
              </li>
            ))}
          </ul>

          <label className="block text-[12px] font-medium text-muted-foreground">
            {tx("settings.memory.skills.candidate", "候选正文（留空则取最新待审阅建议）")}
            <Textarea
              aria-label={tx("settings.memory.skills.candidate", "候选正文（留空则取最新待审阅建议）")}
              className={cn("mt-1 min-h-[96px] text-[13px]", FIELD_CLASS)}
              value={candidate}
              onChange={(event) => {
                setCandidate(event.target.value);
                setReport(null);
                setReportCandidate(null);
              }}
            />
          </label>

          <label className="block text-[12px] font-medium text-muted-foreground">
            {tx("settings.memory.skills.cases", "回测用例（每行一条，* 开头为必选）")}
            <Textarea
              aria-label={tx("settings.memory.skills.cases", "回测用例（每行一条，* 开头为必选）")}
              className={cn("mt-1 min-h-[72px] text-[13px]", FIELD_CLASS)}
              placeholder={"*先读文件\n改完跑测试"}
              value={caseLines}
              onChange={(event) => setCaseLines(event.target.value)}
            />
          </label>

          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={busy !== null} onClick={() => void handleBacktest()}>
              {busy === "backtest" ? (
                <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="mr-1 h-3.5 w-3.5" />
              )}
              {tx("settings.memory.skills.runBacktest", "运行配对回测")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={busy !== null || !canAdopt}
              onClick={() => void handleAdopt()}
            >
              {tx("settings.memory.skills.adopt", "采纳候选")}
            </Button>
          </div>

          {report ? (
            <div
              data-testid="skill-backtest-result"
              className={cn(
                "rounded-md border px-3 py-2 text-[12px]",
                report.accepted
                  ? "border-emerald-500/40 bg-emerald-500/[0.06]"
                  : "border-amber-500/40 bg-amber-500/[0.06]",
              )}
            >
              <p className="font-medium text-foreground">
                {VERDICT_LABEL[report.verdict] ?? report.verdict}
                {` · 基线 ${report.baseline_score.toFixed(2)} → 候选 ${report.candidate_score.toFixed(2)}`}
              </p>
              <ul className="mt-1 space-y-0.5 text-muted-foreground">
                {report.cases.map((item) => (
                  <li key={item.key}>
                    {`${item.key}：${item.baseline_score.toFixed(2)} → ${item.candidate_score.toFixed(2)}`}
                  </li>
                ))}
              </ul>
              {report.regressions.length ? (
                <p className="mt-1 text-destructive">
                  {`回归用例：${report.regressions.join("、")}`}
                </p>
              ) : null}
            </div>
          ) : null}

          {history.length ? (
            <div className="space-y-1">
              <p className="flex items-center gap-1 text-[12px] font-medium text-muted-foreground">
                <History className="h-3.5 w-3.5" />
                {tx("settings.memory.skills.history", "回测历史")}
              </p>
              <ul className="space-y-0.5 text-[12px] text-muted-foreground">
                {history.map((item) => (
                  <li key={item.id}>
                    {`${VERDICT_LABEL[item.verdict] ?? item.verdict} · v${item.baseline_version} vs v${item.candidate_version}`}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
