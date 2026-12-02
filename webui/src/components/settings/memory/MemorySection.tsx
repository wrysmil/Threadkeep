import { Suspense, lazy, useState } from "react";
import { useTranslation } from "react-i18next";

import { SegmentedControl } from "@/components/ui/segmented-control";
import { EpisodeListView } from "./EpisodeListView";
import { MemoryListView } from "./MemoryListView";
import { MemoryRelationView } from "./MemoryRelationView";
import { RuntimeMemoryView } from "./RuntimeMemoryView";

// 项目文档页带 Markdown 渲染器（streamdown）与语法高亮，体积远大于其它页签；
// 入口静态引入会把它们塞进 entry chunk（构建守卫会拦），这里按需加载。
const ProjectDocumentsView = lazy(() =>
  import("./ProjectDocumentsView").then((module) => ({ default: module.ProjectDocumentsView })),
);

type MemoryTab = "runtime" | "documents" | "semantic" | "episode" | "relation";

const MEMORY_TABS: Array<{ value: MemoryTab; labelKey: string; defaultLabel: string }> = [
  { value: "runtime", labelKey: "settings.memory.tabRuntime", defaultLabel: "Runtime memory" },
  { value: "documents", labelKey: "settings.memory.tabDocuments", defaultLabel: "Project documents" },
  { value: "semantic", labelKey: "settings.memory.tabSemantic", defaultLabel: "Semantic memory" },
  { value: "episode", labelKey: "settings.memory.tabEpisode", defaultLabel: "Episode memory" },
  { value: "relation", labelKey: "settings.memory.tabRelation", defaultLabel: "Relations" },
];

export function MemorySection() {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const [tab, setTab] = useState<MemoryTab>("runtime");
  const [documentsDirty, setDocumentsDirty] = useState(false);
  const [documentsBusy, setDocumentsBusy] = useState(false);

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
          onChange={(next) => {
            if (next === tab || documentsBusy) return;
            if (documentsDirty && !window.confirm(t("settings.memory.projectDocuments.discard"))) return;
            setDocumentsDirty(false);
            setTab(next);
          }}
          className="w-fit max-w-full gap-1 rounded-none bg-transparent p-0 sm:gap-3"
          itemClassName="rounded-none border-b-2 border-transparent bg-transparent px-1.5 py-2 aria-selected:border-primary aria-selected:bg-transparent aria-selected:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
        <span
          data-testid="memory-always-on"
          title={tx(
            "settings.memory.alwaysOnHint",
            "记忆始终开启，不提供关闭入口",
          )}
          className="inline-flex items-center gap-1.5 rounded-full border border-border/60 bg-muted/40 px-2 py-0.5 text-[11px] text-muted-foreground"
        >
          <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
          {tx("settings.memory.alwaysOn", "记忆已开启")}
        </span>
      </div>
      {tab === "semantic" && <MemoryListView />}
      {tab === "episode" && <EpisodeListView />}
      {tab === "relation" && <MemoryRelationView />}
      {tab === "runtime" && <RuntimeMemoryView />}
      {tab === "documents" && (
        <Suspense
          fallback={
            <p className="py-6 text-center text-[12px] text-muted-foreground">正在加载项目文档…</p>
          }
        >
          <ProjectDocumentsView onDirtyChange={setDocumentsDirty} onBusyChange={setDocumentsBusy} />
        </Suspense>
      )}
    </div>
  );
}
