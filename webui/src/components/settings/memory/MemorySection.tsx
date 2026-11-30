import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { SegmentedControl } from "@/components/ui/segmented-control";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { useClient } from "@/providers/ClientProvider";
import { BacktestPanel } from "./BacktestPanel";
import { DocumentsPanel } from "./DocumentsPanel";
import { EpisodeListView } from "./EpisodeListView";
import { HotMemoryPanel } from "./HotMemoryPanel";
import { SkillsPanel } from "./SkillsPanel";
import { EvolutionPanel } from "./EvolutionPanel";
import { MemoryListView } from "./MemoryListView";
import { MemoryRelationView } from "./MemoryRelationView";
import { MemorySpacesPanel } from "./MemorySpacesPanel";
import type { SettingsPayload } from "@/lib/types";

type MemoryTab =
  | "spaces"
  | "hot"
  | "documents"
  | "episode"
  | "relation"
  | "evolution"
  | "skills"
  | "backtest";

const MEMORY_TABS: Array<{ value: MemoryTab; labelKey: string; defaultLabel: string }> = [
  { value: "spaces", labelKey: "settings.memory.tabSpaces", defaultLabel: "记忆空间" },
  { value: "hot", labelKey: "settings.memory.tabHot", defaultLabel: "热记忆" },
  { value: "documents", labelKey: "settings.memory.tabDocuments", defaultLabel: "项目档案" },
  { value: "episode", labelKey: "settings.memory.tabEpisode", defaultLabel: "对话记录" },
  { value: "relation", labelKey: "settings.memory.tabRelation", defaultLabel: "关系" },
  { value: "evolution", labelKey: "settings.memory.tabEvolution", defaultLabel: "自进化" },
  { value: "skills", labelKey: "settings.memory.tabSkills", defaultLabel: "技能进化" },
  { value: "backtest", labelKey: "settings.memory.tabBacktest", defaultLabel: "回测" },
];

const MEMORY_TAB_VALUES = new Set<MemoryTab>(MEMORY_TABS.map((item) => item.value));

function readMemoryTabFromHash(): MemoryTab {
  if (typeof window === "undefined") return "spaces";
  const raw = window.location.hash.startsWith("#")
    ? window.location.hash.slice(1)
    : window.location.hash;
  const query = raw.includes("?") ? raw.slice(raw.indexOf("?") + 1) : "";
  const value = new URLSearchParams(query).get("tab");
  return value && MEMORY_TAB_VALUES.has(value as MemoryTab)
    ? (value as MemoryTab)
    : "spaces";
}

function writeMemoryTabToHash(tab: MemoryTab): void {
  if (typeof window === "undefined") return;
  const raw = window.location.hash.startsWith("#")
    ? window.location.hash.slice(1)
    : window.location.hash;
  const [path, query = ""] = raw.split("?", 2);
  const params = new URLSearchParams(query);
  params.set("tab", tab);
  const next = `#${path || "/memory"}?${params.toString()}`;
  window.history.replaceState(
    null,
    "",
    `${window.location.pathname}${window.location.search}${next}`,
  );
}

export function MemorySection({
  settings,
  onSettingsChange,
}: {
  settings: SettingsPayload | null;
  onSettingsChange: (payload: SettingsPayload) => void;
}) {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const { client } = useClient();
  // 记忆空间承接长期信息，并支持 `#/memory?tab=...` 深链接。
  const [tab, setTab] = useState<MemoryTab>(readMemoryTabFromHash);
  const initialEnabled = settings?.runtime?.memory_enabled ?? false;
  const [enabled, setEnabled] = useState<boolean>(initialEnabled);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A deep link can mount this section before the settings payload lands; adopt
  // the backend value once it does, unless the user already flipped the switch.
  const userToggled = useRef(false);
  useEffect(() => {
    if (userToggled.current || !settings) return;
    setEnabled(settings.runtime?.memory_enabled ?? false);
  }, [settings]);

  useEffect(() => {
    const sync = () => setTab(readMemoryTabFromHash());
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);

  const changeTab = (next: MemoryTab) => {
    setTab(next);
    writeMemoryTabToHash(next);
  };

  const persist = async (next: boolean) => {
    setSaving(true);
    setError(null);
    try {
      const payload = await client.requestMutation<Record<string, unknown>>(
        "settings.agent.update",
        { memory_enabled: next },
      );
      if (payload && typeof payload === "object" && "runtime" in payload) {
        onSettingsChange(payload as unknown as SettingsPayload);
      }
      notifySaved();
    } catch (err) {
      setEnabled(!next);
      setError((err as Error).message);
      notifySaveFailed((err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const onToggle = (next: boolean) => {
    if (next === enabled || saving) return;
    userToggled.current = true;
    setEnabled(next);
    void persist(next);
  };

  const onLabel = tx("settings.memory.masterToggleOn", "On");
  const offLabel = tx("settings.memory.masterToggleOff", "Off");
  const toggleHint = t("settings.memory.masterToggleDescription");

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-border/60 pb-2">
        <SegmentedControl
          mode="tabs"
          ariaLabel={tx("settings.memory.tabsLabel", "Memory sections")}
          value={tab}
          options={MEMORY_TABS.map(({ value, labelKey, defaultLabel }) => ({
            value,
            label: tx(labelKey, defaultLabel),
          }))}
          onChange={changeTab}
          className="w-fit max-w-full bg-primary/[0.06]"
          itemClassName="focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
        <div className="flex items-center gap-2.5" data-testid="memory-master-toggle">
          <span className="text-[12px] font-medium text-[hsl(var(--text-body))]">
            {t("settings.memory.masterToggleTitle")}
          </span>
          <button
            type="button"
            role="switch"
            aria-checked={enabled}
            aria-label={tx("settings.memory.masterToggleAria", "Toggle memory extraction")}
            title={`${toggleHint}（${enabled ? onLabel : offLabel}）`}
            disabled={saving}
            onClick={() => onToggle(!enabled)}
            className={
              "inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border transition-colors duration-150 ease-out " +
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 " +
              "disabled:cursor-not-allowed disabled:opacity-60 " +
              (enabled
                ? "border-primary bg-primary"
                : "border-input bg-input")
            }
          >
            <span
              className={
                "inline-block h-4 w-4 transform rounded-full bg-background shadow-sm ring-0 transition-transform duration-150 ease-out " +
                (enabled ? "translate-x-4" : "translate-x-0.5")
              }
            />
          </button>
        </div>
      </div>
      {settings?.runtime?.workspace_path ? (
        <p
          data-testid="memory-workspace"
          className="truncate text-[11px] text-muted-foreground"
          title={settings.runtime.workspace_path}
        >
          {t("settings.memory.workspaceLabel", {
            defaultValue: "当前工作区：{{path}}",
            path: settings.runtime.workspace_path,
          })}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="text-xs text-destructive">{error}</p>
      ) : null}
      {tab === "spaces" && (
        <div className="space-y-4">
          <MemorySpacesPanel />
          <div className="border-t border-border/50 pt-3">
            <h3 className="mb-2 text-[13px] font-medium text-foreground">
              {tx("settings.memory.longTermTitle", "长期信息")}
            </h3>
            <MemoryListView />
          </div>
        </div>
      )}
      {tab === "hot" && <HotMemoryPanel onOpenSpaces={() => changeTab("spaces")} />}
      {tab === "documents" && <DocumentsPanel />}
      {tab === "episode" && <EpisodeListView />}
      {tab === "relation" && <MemoryRelationView />}
      {tab === "evolution" && <EvolutionPanel />}
      {tab === "skills" && <SkillsPanel />}
      {tab === "backtest" && <BacktestPanel onOpenSkills={() => changeTab("skills")} />}
    </div>
  );
}
