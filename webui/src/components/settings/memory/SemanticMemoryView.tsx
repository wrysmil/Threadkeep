import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Loader2, Plus, RefreshCcw, Search } from "lucide-react";
import { useTranslation } from "react-i18next";

import { DeleteConfirm } from "@/components/DeleteConfirm";
import { Button } from "@/components/ui/button";
import { ForceGraph } from "@/components/ui/force-graph";
import { Input } from "@/components/ui/input";
import { SelectMenu } from "@/components/ui/select-menu";
import {
  deleteMemory,
  fetchRelatedMemories,
  fetchSemanticEntities,
  fetchSemanticGraph,
  recallSemanticMemories,
} from "@/lib/api";
import type {
  MemoryType, MemoryWorkspace, SemanticEntitiesPayload, SemanticGraphPayload,
  SemanticMemoryPayload, SemanticRecallMode,
} from "@/lib/types";
import { useClient } from "@/providers/ClientProvider";

import { MemoryEditDialog } from "./MemoryEditDialog";
import { MemoryListView } from "./MemoryListView";
import {
  ImportanceBadge, MemoryTime, WorkspaceLabels, useMemoryCopy,
} from "./MemoryPresentation";

type ViewTab = "overview" | "recall" | "content" | "entities";
const TYPES: MemoryType[] = ["fact", "preference", "rule", "skill", "experience", "error"];
const PANEL = "ms-panel min-w-0 rounded-xl border border-border/70 bg-card";

export function SemanticMemoryView() {
  const { text } = useMemoryCopy();
  const { token } = useClient();
  const [tab, setTab] = useState<ViewTab>("overview");
  const [selectedId, setSelectedId] = useState("");
  const [workspaces, setWorkspaces] = useState<MemoryWorkspace[] | null>(null);
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const [workspaceReload, setWorkspaceReload] = useState(0);
  const [recallSeed, setRecallSeed] = useState("");
  const [editing, setEditing] = useState(false);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let current = true;
    void fetchSemanticGraph(token, { workspace: "default", limit: 1 }).then((result) => {
      if (!current) return;
      const available = result.workspace_options ?? [];
      setWorkspaces([
        ...available.filter((item) => item.id !== "default"),
        ...available.filter((item) => item.id === "default"),
      ]);
      setWorkspaceError(null);
    }).catch((reason: unknown) => {
      if (current) setWorkspaceError(String(reason));
    });
    return () => { current = false; };
  }, [token, workspaceReload]);

  const selectedWorkspace = workspaces?.find((item) => item.id === selectedId) ?? workspaces?.[0];
  const workspace = selectedWorkspace?.id ?? "";
  const options = [
    { value: "overview", label: text("概览", "Overview") },
    { value: "recall", label: text("检索", "Recall") },
    { value: "content", label: text("内容", "Content") },
    { value: "entities", label: text("实体", "Entities") },
  ] satisfies Array<{ value: ViewTab; label: string }>;

  const openRecall = (query = "") => {
    setRecallSeed(query);
    setTab("recall");
  };

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="semantic-memory-view">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight">{text("记忆空间", "Memory space")}</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            {text("检索长期记忆、查看关系，并按工作区管理内容。", "Search, inspect, and manage long-term memory by workspace.")}
          </p>
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <label className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
            {text("范围", "Scope")}
            <SelectMenu
              ariaLabel={text("记忆工作区", "Memory workspace")}
              className="w-52"
              value={workspace}
              disabled={!selectedWorkspace}
              placeholder={workspaces === null && !workspaceError
                ? text("加载中", "Loading")
                : text("无可用工作区", "No available workspaces")}
              options={(workspaces ?? []).map((item) => ({ value: item.id, label: item.name, hint: item.path }))}
              onChange={(next) => { setSelectedId(next); setRecallSeed(""); }}
            />
          </label>
          <Button size="sm" disabled={!selectedWorkspace} onClick={() => setEditing(true)}>
            <Plus className="mr-1.5 h-4 w-4" aria-hidden />
            {text("存入记忆", "Remember")}
          </Button>
        </div>
      </div>

      <MemoryTabs
        ariaLabel={text("语义记忆页面", "Semantic memory views")}
        value={tab}
        options={options}
        onChange={(next) => { setRecallSeed(""); setTab(next); }}
      />

      {workspaceError && <ErrorState error={workspaceError} onRetry={() => {
        setWorkspaceError(null);
        setWorkspaceReload((value) => value + 1);
      }} />}
      {!workspaceError && workspaces === null && <Loading />}
      {workspaces?.length === 0 && <Empty>{text("暂无工作区", "No workspaces yet")}</Empty>}
      {selectedWorkspace && <div key={tab + "-" + workspace} className="motion-fade-in-up min-w-0">
        {tab === "overview" && (
          <OverviewView key={workspace} workspace={workspace} revision={revision} onOpenRecall={openRecall} />
        )}
        {tab === "recall" && (
          <RecallView
            key={workspace}
            workspace={workspace}
            scopeName={selectedWorkspace.name}
            seed={recallSeed}
          />
        )}
        {tab === "content" && <MemoryListView key={workspace + "-" + revision} workspaceOverride={workspace} />}
        {tab === "entities" && <EntitiesView key={workspace + "-" + revision} workspace={workspace} />}
      </div>}
      {editing && workspaces && selectedWorkspace && (
        <MemoryEditDialog
          memory={null}
          workspaces={workspaces}
          initialWorkspace={workspace}
          onClose={() => setEditing(false)}
          onSaved={() => { setEditing(false); setRevision((value) => value + 1); }}
        />
      )}
    </div>
  );
}

function MemoryTabs<T extends string>({ value, options, onChange, ariaLabel }: {
  value: T;
  options: Array<{ value: T; label: string }>;
  onChange: (value: T) => void;
  ariaLabel: string;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const [indicator, setIndicator] = useState({ left: 0, width: 0 });

  const measure = useCallback(() => {
    const active = listRef.current?.querySelector<HTMLButtonElement>(`[data-value="${value}"]`);
    if (active) setIndicator({ left: active.offsetLeft, width: active.offsetWidth });
  }, [value]);

  useLayoutEffect(measure, [measure]);
  useEffect(() => {
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [measure]);

  return (
    <div
      ref={listRef}
      role="tablist"
      aria-label={ariaLabel}
      className="ms-tabs flex w-fit gap-3 border-b border-border/60"
    >
      {options.map((option) => {
        const selected = value === option.value;
        return (
          <button
            key={option.value}
            type="button"
            role="tab"
            data-value={option.value}
            aria-selected={selected}
            onClick={() => onChange(option.value)}
            className={
              "shrink-0 whitespace-nowrap px-1.5 py-2 text-sm font-medium transition-colors " +
              (selected ? "text-foreground" : "text-muted-foreground hover:text-foreground")
            }
          >
            {option.label}
          </button>
        );
      })}
      <span
        aria-hidden
        className="ms-tab-indicator"
        style={{ transform: `translateX(${indicator.left}px)`, width: indicator.width }}
      />
    </div>
  );
}

function OverviewView({ workspace, revision, onOpenRecall }: {
  workspace: string;
  revision: number;
  onOpenRecall: (query?: string) => void;
}) {
  const { token } = useClient();
  const { text } = useMemoryCopy();
  const { t } = useTranslation();
  const [data, setData] = useState<SemanticGraphPayload | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let current = true;
    void fetchSemanticGraph(token, { workspace }).then((result) => {
      if (current) { setData(result); setError(null); }
    }).catch((reason: unknown) => {
      if (current) setError(String(reason));
    });
    return () => { current = false; };
  }, [token, workspace, revision, refresh]);

  const nodes = useMemo(() => (data?.items ?? []).map((item) => ({
    id: item.id, label: (item.subject || item.content).slice(0, 42),
    group: item.type, weight: Math.max(1, item.importance_score * 5),
  })), [data]);
  const edges = useMemo(() => (data?.edges ?? []).map((edge) => ({
    source: edge.source_id, target: edge.target_id, label: edge.relation, weight: edge.weight,
  })), [data]);

  const reload = () => { setError(null); setRefresh((value) => value + 1); };
  if (error) return <ErrorState error={error} onRetry={reload} />;
  if (!data) return <Loading />;
  const selectedMemory = data.items.find((item) => item.id === selected);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>{data.total} {text("条记忆", "memories")} · {data.edges.length} {text("条关系", "relations")}</span>
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => onOpenRecall()}>{text("检索记忆", "Recall memory")}</Button>
          <Button size="sm" variant="ghost" onClick={reload}>
            <RefreshCcw className="mr-1.5 h-3.5 w-3.5" aria-hidden />{text("刷新", "Refresh")}
          </Button>
        </div>
      </div>
      <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(15rem,21rem)]">
        <div className={PANEL + " overflow-hidden"}>
          <ForceGraph
            nodes={nodes}
            edges={edges}
            activeId={selected ?? undefined}
            onSelect={setSelected}
            directed
            heightClassName="h-[330px] sm:h-[470px]"
            ariaLabel={text("语义记忆关系图", "Semantic memory graph")}
            emptyLabel={text("还没有可展示的关系", "No relations to show yet")}
            footer={
              <p className="flex justify-between border-t border-border/60 px-3 py-2 text-xs text-muted-foreground">
                {nodes.length} / {data.total} {text("个节点", "nodes")}
              </p>
            }
          />
        </div>
        <aside className={PANEL + " p-4"}>
          <h3 className="text-sm font-medium">{text("节点详情", "Node details")}</h3>
          {selectedMemory ? (
            <>
              <p className="mt-3 whitespace-pre-wrap break-words text-sm leading-6">{selectedMemory.content}</p>
              <div className="my-3 flex flex-wrap gap-2 text-xs text-muted-foreground">
                <span>{t("settings.memory.type." + selectedMemory.type, { defaultValue: selectedMemory.type })}</span>
                <ImportanceBadge value={selectedMemory.importance_score} />
              </div>
              <Button
                size="sm" className="w-full"
                onClick={() => onOpenRecall((selectedMemory.subject || selectedMemory.content).slice(0, 200))}
              >
                {text("围绕它检索", "Recall around it")}
              </Button>
              <div className="mt-4 border-t border-border/60 pt-3">
                <h4 className="mb-2 text-xs font-medium">{text("关联记忆", "Related memories")}</h4>
                <RelatedMemories key={selectedMemory.id} id={selectedMemory.id} workspace={workspace} />
              </div>
            </>
          ) : (
            <p className="mt-3 text-sm text-muted-foreground">{text("选择一个节点查看详情。", "Select a node to inspect it.")}</p>
          )}
        </aside>
      </div>
    </div>
  );
}

type RecallRequest = { query: string; mode: SemanticRecallMode; type: MemoryType | "" };

function RecallView({ workspace, scopeName, seed }: { workspace: string; scopeName: string; seed: string }) {
  const { token } = useClient();
  const { text } = useMemoryCopy();
  const { t } = useTranslation();
  const [query, setQuery] = useState(seed);
  const [mode, setMode] = useState<SemanticRecallMode>("smart");
  const [type, setType] = useState<MemoryType | "">("");
  const [submitted, setSubmitted] = useState<RecallRequest | null>(() => (
    seed ? { query: seed, mode: "smart", type: "" } : null
  ));
  const [items, setItems] = useState<SemanticMemoryPayload[]>([]);
  const [loading, setLoading] = useState(Boolean(seed));
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (submitted === null) return;
    let current = true;
    void recallSemanticMemories(token, submitted.query, {
      mode: submitted.mode, type: submitted.type || undefined,
      workspace, limit: 10,
    }).then((result) => {
      if (current) setItems(result.items);
    }).catch((reason: unknown) => {
      if (current) setError(String(reason));
    }).finally(() => {
      if (current) setLoading(false);
    });
    return () => { current = false; };
  }, [token, submitted, workspace]);

  const search = () => {
    if (!query.trim()) return;
    setError(null);
    setLoading(true);
    setItems([]);
    setSubmitted({ query: query.trim(), mode, type });
  };

  return (
    <div className="space-y-4">
      <form
        className={PANEL + " space-y-3 p-4 transition-shadow focus-within:shadow-md"}
        onSubmit={(event) => { event.preventDefault(); search(); }}
      >
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input
            type="search" value={query} maxLength={200}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={text("搜索记忆、项目或决策", "Search memories, projects or decisions")}
            className="h-10 pl-9"
            aria-label={text("搜索语义记忆", "Search semantic memory")}
          />
        </div>
        <div className="flex flex-wrap items-end justify-end gap-2">
          <label className="grid gap-1 text-xs text-muted-foreground">
            {text("分类", "Type")}
            <SelectMenu
              ariaLabel={text("分类", "Type")}
              className="w-32"
              value={type}
              options={[
                { value: "", label: text("全部分类", "All types") },
                ...TYPES.map((value) => ({
                  value,
                  label: t("settings.memory.type." + value, { defaultValue: value }),
                })),
              ]}
              onChange={(next) => setType(next as MemoryType | "")}
            />
          </label>
          <label className="grid gap-1 text-xs text-muted-foreground">
            {text("模式", "Mode")}
            <SelectMenu
              ariaLabel={text("模式", "Mode")}
              className="w-32"
              value={mode}
              options={[
                { value: "smart", label: text("智能召回", "Smart") },
                { value: "keyword", label: text("关键词", "Keyword") },
                { value: "basic", label: text("基础匹配", "Basic") },
              ]}
              onChange={(next) => setMode(next as SemanticRecallMode)}
            />
          </label>
          <Button size="sm" type="submit" disabled={!query.trim() || loading}>
            {loading && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" aria-hidden />}
            {text("直接检索", "Recall")}
          </Button>
        </div>
      </form>
      <div className={PANEL + " flex flex-wrap items-baseline justify-between gap-2 px-4 py-3 text-sm"}>
        <span className="font-medium">{text("本次检索范围", "Search scope")}</span>
        <span className="text-muted-foreground">{scopeName}</span>
      </div>
      {error && <ErrorState error={error} onRetry={search} />}
      {submitted && !error && !loading && (
        <section className="motion-stagger space-y-2">
          <div className="flex justify-between gap-2 text-sm">
            <h3 className="font-medium">{text("原始召回内容", "Recalled evidence")}</h3>
            <span role="status" className="text-muted-foreground">{items.length} {text("条结果", "results")}</span>
          </div>
          {items.length === 0 && <Empty>{text("没有找到匹配的记忆。", "No matching memories found.")}</Empty>}
          {items.map((item) => (
            <MemoryCard
              key={item.id} memory={item} workspace={workspace}
              onForget={() => setItems((previous) => previous.filter(({ id }) => id !== item.id))}
            />
          ))}
        </section>
      )}
    </div>
  );
}

function EntitiesView({ workspace }: { workspace: string }) {
  const { token } = useClient();
  const { text } = useMemoryCopy();
  const [draft, setDraft] = useState("");
  const [selected, setSelected] = useState("");
  const [data, setData] = useState<SemanticEntitiesPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const requestId = useRef(0);

  const load = useCallback(async (name: string) => {
    const request = ++requestId.current;
    setLoading(true);
    setError(null);
    try {
      const result = await fetchSemanticEntities(token, { workspace, entity: name || undefined });
      if (request === requestId.current) setData(result);
    } catch (reason) {
      if (request === requestId.current) setError(String(reason));
    } finally {
      if (request === requestId.current) setLoading(false);
    }
  }, [token, workspace]);

  useEffect(() => {
    void load("");
    return () => { requestId.current += 1; };
  }, [load]);

  const select = (name: string) => {
    setDraft(name);
    setSelected(name);
    void load(name);
  };

  return (
    <div className="grid gap-3 lg:grid-cols-[minmax(13rem,18rem)_minmax(0,1fr)]">
      <section className={PANEL + " p-4"}>
        <form className="flex gap-2" onSubmit={(event) => { event.preventDefault(); select(draft.trim()); }}>
          <Input
            value={draft} onChange={(event) => setDraft(event.target.value)}
            placeholder={text("输入实体名称", "Enter an entity")}
            aria-label={text("搜索实体", "Search entities")}
          />
          <Button type="submit" size="sm" variant="outline">{text("搜索", "Search")}</Button>
        </form>
        {data?.entities.length ? (
          <ul className="mt-4 space-y-1">
            {data.entities.map((item) => (
              <li key={item.name}>
                <button
                  type="button" onClick={() => select(item.name)}
                  aria-pressed={selected === item.name}
                  className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-sm hover:bg-muted/60 aria-pressed:bg-muted"
                >
                  <span className="break-words">{item.name}</span>
                  <span className="text-muted-foreground">{item.count}</span>
                </button>
              </li>
            ))}
          </ul>
        ) : !loading && !error && (
          <p className="mt-4 text-sm text-muted-foreground">{text("暂无实体索引。", "No indexed entities yet.")}</p>
        )}
      </section>
      <section className="min-w-0 space-y-2">
        {loading ? <Loading /> : error ? <ErrorState error={error} onRetry={() => void load(selected)} /> : (
          <>
            <h3 className="text-sm font-medium">
              {selected ? text("实体相关记忆", "Memories for this entity") : text("选择实体查看相关记忆", "Select an entity to view related memories")}
            </h3>
            {selected && !data?.items.length && <Empty>{text("没有匹配的记忆。", "No matching memories.")}</Empty>}
            <div className="motion-stagger space-y-2">
              {data?.items.map((item) => (
                <MemoryCard key={item.id} memory={item} workspace={workspace} onForget={() => void load(selected)} />
              ))}
            </div>
          </>
        )}
      </section>
    </div>
  );
}

function RelatedMemories({ id, workspace }: { id: string; workspace: string }) {
  const { token } = useClient();
  const { text } = useMemoryCopy();
  const [data, setData] = useState<SemanticGraphPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let current = true;
    void fetchRelatedMemories(token, id, { workspace, limit: 8 }).then((result) => {
      if (current) setData(result);
    }).catch((reason: unknown) => {
      if (current) setError(String(reason));
    });
    return () => { current = false; };
  }, [id, token, workspace, retry]);

  if (error) return <ErrorState error={error} onRetry={() => { setError(null); setRetry((value) => value + 1); }} />;
  if (!data) return <p role="status" className="text-xs text-muted-foreground">{text("加载中…", "Loading…")}</p>;
  if (!data.items.length) return <p className="text-xs text-muted-foreground">{text("没有关联记忆。", "No related memories.")}</p>;

  return (
    <ul className="space-y-2">
      {data.items.map((item) => {
        const relations = data.edges.filter((edge) => edge.source_id === item.id || edge.target_id === item.id);
        return (
          <li key={item.id} className="rounded-lg bg-muted/50 px-2.5 py-2 text-xs leading-5">
            <p className="break-words">{item.content}</p>
            <p className="break-words text-muted-foreground">{relations.map((edge) => edge.relation).join(" · ")}</p>
          </li>
        );
      })}
    </ul>
  );
}

function MemoryCard({ memory, workspace, onForget }: {
  memory: SemanticMemoryPayload;
  workspace: string;
  onForget: () => void;
}) {
  const { text } = useMemoryCopy();
  const { t } = useTranslation();
  const { client } = useClient();
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [showRelated, setShowRelated] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const copyId = async () => {
    try {
      await navigator.clipboard.writeText(memory.id);
      setNotice(text("已复制 ID", "ID copied"));
    } catch {
      setNotice(text("复制失败，可选中上方 ID 手动复制。", "Copy failed. Select the ID above to copy it."));
    }
  };

  const forget = async () => {
    setNotice(null);
    setDeleting(true);
    try {
      await deleteMemory(client, memory.id);
      onForget();
    } catch {
      setNotice(text("忘记失败，请重试。", "Could not forget this memory. Try again."));
    } finally {
      setDeleting(false);
    }
  };

  return (
    <article className={PANEL + " motion-hover-lift p-4"}>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span className="rounded-md bg-muted px-1.5 py-0.5">
          {t("settings.memory.type." + memory.type, { defaultValue: memory.type })}
        </span>
        <WorkspaceLabels workspaces={memory.workspaces} />
        {memory.relevance != null && <span>{text("相关度", "Relevance")} {memory.relevance.toFixed(2)}</span>}
        <ImportanceBadge value={memory.importance_score} />
      </div>
      <p className="my-3 whitespace-pre-wrap break-words text-sm leading-6">{memory.content}</p>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-2">
        <div className="flex min-w-0 flex-wrap gap-2 text-xs text-muted-foreground">
          <MemoryTime value={memory.created_at} />
          <span className="break-all">{memory.id}</span>
        </div>
        <div className="flex flex-wrap gap-1">
          <Button
            size="sm" variant="outline" aria-expanded={showRelated} onClick={() => setShowRelated(!showRelated)}
          >
            {showRelated ? text("收起关联", "Hide relations") : text("查看关联", "Related")}
          </Button>
          <Button size="sm" variant="outline" onClick={() => void copyId()}>{text("复制 ID", "Copy ID")}</Button>
          <Button size="sm" variant="ghost" className="text-destructive" disabled={deleting} onClick={() => setDeleteOpen(true)}>
            {text("忘记", "Forget")}
          </Button>
        </div>
      </div>
      {notice && <p role="status" className="mt-2 text-xs text-muted-foreground">{notice}</p>}
      {showRelated && (
        <div className="mt-3 border-t border-border/60 pt-3">
          <RelatedMemories id={memory.id} workspace={workspace} />
        </div>
      )}
      <DeleteConfirm
        open={deleteOpen}
        title={text("忘记这条记忆？", "Forget this memory?")}
        titleIsSentence
        onCancel={() => setDeleteOpen(false)}
        onConfirm={() => { setDeleteOpen(false); void forget(); }}
      />
    </article>
  );
}

function Loading() {
  const { text } = useMemoryCopy();
  return (
    <div role="status" aria-label={text("加载中", "Loading")} className="space-y-3 py-2">
      <div className="ms-skeleton motion-shimmer h-20 w-full" />
      <div className="ms-skeleton motion-shimmer h-44 w-full" />
    </div>
  );
}

function Empty({ children }: { children: string }) {
  return <p className={PANEL + " motion-fade-in-up px-4 py-10 text-center text-sm text-muted-foreground"}>{children}</p>;
}

function ErrorState({ error, onRetry }: { error: string; onRetry: () => void }) {
  const { text } = useMemoryCopy();
  return (
    <div role="alert" className="motion-scale-in rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive">
      <p className="break-words">{error}</p>
      <Button size="sm" variant="ghost" onClick={onRetry}>{text("重试", "Retry")}</Button>
    </div>
  );
}
