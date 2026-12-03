import { useCallback, useEffect, useRef, useState } from "react";
import { Archive, ChevronLeft, Copy, FileText, Plus, RefreshCw, Search, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button, buttonVariants } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { SelectMenu } from "@/components/ui/select-menu";
import {
  ApiError, archiveProjectDocument, createProjectDocument, deleteProjectDocument, fetchProjectDocument,
  listProjectDocumentWorkspaces, listProjectDocuments, updateProjectDocument,
  type ProjectDocumentArchiveInput, type ProjectDocumentCreateInput, type ProjectDocumentDetail,
  type ProjectDocumentListPayload, type ProjectDocumentStatus, type ProjectDocumentSummary,
  type ProjectDocumentUpdateInput, type ProjectDocumentWorkspace,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";
import { ProjectDocumentEditor, ProjectDocumentPreview, type ProjectDocumentDraft } from "./ProjectDocumentEditor";

type PendingWrite = { started: number } & (
  | { action: "create"; payload: ProjectDocumentCreateInput }
  | { action: "update"; payload: ProjectDocumentUpdateInput }
  | { action: "archive" | "delete"; payload: ProjectDocumentArchiveInput }
);
type EditSession = { base: ProjectDocumentDetail | null; draft: ProjectDocumentDraft };
const EMPTY_DRAFT = { title: "", description: "", content: "", sourcePathText: "" };
const IDEMPOTENCY_WINDOW_MS = 24 * 60 * 60 * 1000;

function toDraft(document: ProjectDocumentDetail): ProjectDocumentDraft {
  return {
    title: document.title, description: document.description, content: document.content,
    sourcePathText: document.sourcePaths?.join("\n") ?? "",
  };
}

function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function ProjectDocumentsView({ onDirtyChange, onBusyChange }: {
  onDirtyChange?: (dirty: boolean) => void;
  onBusyChange?: (busy: boolean) => void;
} = {}) {
  const { t } = useTranslation();
  const text = (key: string) => t(`settings.memory.projectDocuments.${key}`);
  const { client, token } = useClient();
  const [workspaces, setWorkspaces] = useState<ProjectDocumentWorkspace[] | null>(null);
  const [workspaceError, setWorkspaceError] = useState(false);
  const [workspaceReload, setWorkspaceReload] = useState(0);
  const [workspaceId, setWorkspaceId] = useState("");
  const [status, setStatus] = useState<ProjectDocumentStatus>("active");
  const [query, setQuery] = useState("");
  const [list, setList] = useState<{ key: string; workspaceId: string; data: ProjectDocumentListPayload } | null>(null);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [listReload, setListReload] = useState(0);
  const [selected, setSelected] = useState<ProjectDocumentDetail | null>(null);
  const [detailTarget, setDetailTarget] = useState<{ workspaceId: string; id: string } | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState(false);
  const [edit, setEdit] = useState<EditSession | null>(null);
  const [currentRevision, setCurrentRevision] = useState<ProjectDocumentDetail | null>(null);
  const [pending, setPending] = useState<PendingWrite | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [writeNotice, setWriteNotice] = useState<"saved" | "deleted" | null>(null);
  const [confirmAction, setConfirmAction] = useState<"archive" | "delete" | null>(null);
  const busy = useRef(false);
  const listAbort = useRef<AbortController | null>(null);
  const detailAbort = useRef<AbortController | null>(null);
  const confirmTrigger = useRef<HTMLButtonElement | null>(null);
  const editorTrigger = useRef<HTMLButtonElement | null>(null);
  const normalizedQuery = query.trim();
  const listKey = JSON.stringify([workspaceId, status, normalizedQuery]);
  const data = list?.key === listKey ? list.data : null;
  const usage = list?.workspaceId === workspaceId ? list.data.usage : undefined;
  const capacity = usage?.activeLimitBytes
    ? Math.min(100, 100 * usage.activeBytes / usage.activeLimitBytes) : 0;
  const originalDraft = edit?.base ? toDraft(edit.base) : EMPTY_DRAFT;
  const dirty = !!edit && (edit.draft.title !== originalDraft.title
    || edit.draft.description !== originalDraft.description || edit.draft.content !== originalDraft.content
    || edit.draft.sourcePathText !== originalDraft.sourcePathText);

  useEffect(() => { onDirtyChange?.(dirty || !!pending); }, [dirty, pending, onDirtyChange]);
  useEffect(() => {
    if (!dirty && !pending) return;
    const protect = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", protect);
    return () => window.removeEventListener("beforeunload", protect);
  }, [dirty, pending]);

  useEffect(() => {
    const controller = new AbortController();
    setWorkspaceError(false);
    void listProjectDocumentWorkspaces(token, controller.signal).then(({ items }) => {
      if (!controller.signal.aborted) setWorkspaces(items);
    }).catch(() => {
      if (!controller.signal.aborted) setWorkspaceError(true);
    });
    return () => controller.abort();
  }, [token, workspaceReload]);

  // 默认落到第一个项目：不让页面停在「选择项目」的空态。
  useEffect(() => {
    if (!workspaces?.length || workspaceId) return;
    setWorkspaceId(workspaces[0].id);
  }, [workspaces, workspaceId]);

  const loadList = useCallback(async (cursor?: string) => {
    if (!workspaceId) return;
    listAbort.current?.abort();
    const controller = new AbortController();
    listAbort.current = controller;
    setListLoading(true);
    setListError("");
    try {
      const page = await listProjectDocuments(token, {
        workspaceId, status, query: normalizedQuery, cursor, signal: controller.signal,
      });
      if (!controller.signal.aborted) {
        setList((previous) => {
          if (!cursor || previous?.key !== listKey) return { key: listKey, workspaceId, data: page };
          const known = new Set(previous.data.items.map(({ id }) => id));
          return {
            key: listKey, workspaceId,
            data: { ...page, items: [...previous.data.items, ...page.items.filter(({ id }) => !known.has(id))] },
          };
        });
      }
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (failure instanceof ApiError && failure.code === "CURSOR_STALE" && cursor) {
        setListReload((value) => value + 1);
      } else {
        setListError(failure instanceof Error ? failure.message : String(failure));
      }
    } finally {
      if (!controller.signal.aborted) setListLoading(false);
    }
  }, [listKey, normalizedQuery, status, token, workspaceId]);

  useEffect(() => {
    setListError("");
    setListLoading(!!workspaceId);
    const timer = window.setTimeout(() => void loadList(), 0);
    return () => {
      window.clearTimeout(timer);
      listAbort.current?.abort();
    };
  }, [loadList, listReload, normalizedQuery, workspaceId]);

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(searchInput.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const loadDetail = useCallback(async (target: { workspaceId: string; id: string }) => {
    detailAbort.current?.abort();
    const controller = new AbortController();
    detailAbort.current = controller;
    setDetailTarget(target);
    setDetailLoading(true);
    setDetailError(false);
    try {
      const { document } = await fetchProjectDocument(token, target.workspaceId, target.id, controller.signal);
      if (!controller.signal.aborted) setSelected(document);
    } catch {
      if (!controller.signal.aborted) setDetailError(true);
    } finally {
      if (!controller.signal.aborted) setDetailLoading(false);
    }
  }, [token]);

  useEffect(() => () => detailAbort.current?.abort(), [token]);
  useEffect(() => {
    if (!workspaceId || edit || pending || saving) return;
    const refresh = () => {
      setWorkspaceReload((value) => value + 1);
      setListReload((value) => value + 1);
      if (detailTarget) void loadDetail(detailTarget);
    };
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [detailTarget, edit, loadDetail, pending, saving, workspaceId]);

  function canLeaveEditor() {
    return !busy.current && (!(dirty || pending) || window.confirm(text("discard")));
  }

  function clearSelection() {
    detailAbort.current?.abort();
    setDetailLoading(false);
    setDetailError(false);
    setDetailTarget(null);
    setSelected(null);
    setEdit(null);
    setCurrentRevision(null);
    setPending(null);
    setError(null);
    setWriteNotice(null);
  }

  function cancelEdit() {
    if (!canLeaveEditor()) return;
    if (currentRevision) setSelected(currentRevision);
    setCurrentRevision(null);
    setPending(null);
    setError(null);
    setEdit(null);
  }

  async function submit(write: PendingWrite) {
    if (busy.current) return;
    if (Date.now() - write.started >= IDEMPOTENCY_WINDOW_MS) {
      setError(text("expired"));
      setListReload((value) => value + 1);
      if (detailTarget) void loadDetail(detailTarget);
      return;
    }
    busy.current = true;
    setSaving(true);
    onBusyChange?.(true);
    setError(null);
    setWriteNotice(null);
    try {
      const result = await (write.action === "create" ? createProjectDocument(client, write.payload)
        : write.action === "update" ? updateProjectDocument(client, write.payload)
          : write.action === "archive" ? archiveProjectDocument(client, write.payload)
            : deleteProjectDocument(client, write.payload));
      if (result.outcome === "deleted") {
        clearSelection();
        setWriteNotice("deleted");
        setListReload((value) => value + 1);
        return;
      }
      setPending(null);
      setEdit(null);
      setCurrentRevision(null);
      setWriteNotice("saved");
      setSelected(null);
      setStatus(result.document.status);
      setQuery("");
      setSearchInput("");
      setListReload((value) => value + 1);
      await loadDetail(result.document);
    } catch (failure) {
      const apiError = failure instanceof ApiError ? failure : null;
      const code = apiError?.code;
      if (!code && (apiError?.status ?? 500) >= 500) {
        setPending(write);
        setError(text("uncertain"));
      } else {
        setPending(null);
        if ((code === "REVISION_CONFLICT" || code === "DOCUMENT_ARCHIVED") && write.action !== "create") {
          setError(text("conflict"));
          try {
            const { document } = await fetchProjectDocument(token, write.payload.workspaceId, write.payload.id);
            if (write.action === "update") setCurrentRevision(document);
            else setSelected(document);
          } catch {
            setError(text("conflictUnavailable"));
          }
        } else {
          setError(failure instanceof Error ? failure.message : String(failure));
        }
      }
    } finally {
      busy.current = false;
      setSaving(false);
      onBusyChange?.(false);
    }
  }

  function saveDraft() {
    if (!edit || pending) return;
    const { sourcePathText, ...draft } = edit.draft;
    const sourcePaths = sourcePathText.split(/\r?\n/).map((source) => source.trim()).filter(Boolean);
    const payload = { ...draft, sourcePaths, workspaceId, requestId: crypto.randomUUID() };
    const started = Date.now();
    if (edit.base) {
      void submit({ started, action: "update", payload: {
        ...payload, id: edit.base.id, expectedRevision: edit.base.revision,
      } });
    } else {
      void submit({ started, action: "create", payload });
    }
  }

  function open(item: ProjectDocumentSummary) {
    if (!canLeaveEditor()) return;
    clearSelection();
    void loadDetail(item);
  }

  async function copy(content: string) {
    try {
      await navigator.clipboard.writeText(content);
    } catch {
      setError(text("copyFailed"));
    }
  }

  const activeCount = usage?.activeCount;
  const archivedCount = usage?.archivedCount;
  const count = status === "active" ? activeCount : archivedCount;
  const feedback = (
    <>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {pending && <Button type="button" variant="outline" disabled={saving}
        onClick={() => void submit(pending)}>{text("retryWrite")}</Button>}
    </>
  );

  return (
    <div className="motion-stagger min-w-0 space-y-4" data-testid="project-documents-view">
      <header className={cn("relative z-10 flex flex-wrap items-end justify-between gap-x-6 gap-y-3 pb-0.5", detailTarget && "hidden lg:flex")}>
        <div>
          <h2 className="text-base font-semibold tracking-tight">{text("heading")}</h2>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{text("subtitle")}</p>
        </div>
        <div className="flex max-w-full flex-wrap items-end gap-2">
          <label className="flex min-w-0 max-w-full flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">{text("project")}
            <SelectMenu
              ariaLabel={text("project")}
              className="w-[12rem]"
              value={workspaceId}
              disabled={saving || !workspaces?.length}
              placeholder={text("choose")}
              options={(workspaces ?? []).map(({ id, name }) => ({
                value: id,
                label: (workspaces ?? []).filter((project) => project.name === name).length > 1
                  ? name + " · " + id.slice(0, 8)
                  : name,
              }))}
              onChange={(next) => {
                if (!canLeaveEditor()) return;
                clearSelection();
                setWorkspaceId(next);
                setStatus("active");
                setQuery("");
                setSearchInput("");
              }}
            />
          </label>
          {usage && <span className="hidden h-9 items-center rounded-full border px-2.5 text-xs tabular-nums text-muted-foreground sm:flex">
            {formatBytes(usage.activeBytes)} / {formatBytes(usage.activeLimitBytes)}
          </span>}
          <Button type="button" variant="outline" size="icon" className="group h-9 w-9" aria-label={text("refresh")} disabled={saving}
            onClick={() => {
              setWorkspaceReload((value) => value + 1);
              setListReload((value) => value + 1);
              if (detailTarget) void loadDetail(detailTarget);
            }}><RefreshCw size={15} aria-hidden="true"
              className="transition-transform duration-200 ease-out group-hover:rotate-45 motion-reduce:transition-none motion-reduce:group-hover:rotate-0" /></Button>
          <Button type="button" size="sm" className="group h-9 transition-[transform,background-color,box-shadow] duration-200 ease-out hover:-translate-y-px hover:shadow-sm active:translate-y-0 active:scale-[0.98] motion-reduce:transition-none motion-reduce:hover:translate-y-0 motion-reduce:active:scale-100" disabled={!workspaceId || saving}
            onClick={(event) => {
              if (!canLeaveEditor()) return;
              editorTrigger.current = event.currentTarget;
              setWriteNotice(null);
              setError(null);
              setPending(null);
              setCurrentRevision(null);
              setEdit({ base: null, draft: EMPTY_DRAFT });
            }}><Plus size={15} aria-hidden="true"
              className="transition-transform duration-200 ease-out group-hover:rotate-90 motion-reduce:transition-none motion-reduce:group-hover:rotate-0" />{text("new")}</Button>
        </div>
      </header>

      {workspaceError && <p role="alert" className="text-sm text-destructive">{text("workspaceError")}</p>}
      {!workspaceId && workspaces !== null && !workspaces.length && (
        <div className="rounded-control border border-dashed px-6 py-12 text-center text-sm text-muted-foreground">
          {text("noProjects")}
        </div>
      )}
      {workspaceId && <div className={cn("grid grid-cols-2 gap-2.5 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,2fr)]", detailTarget && "hidden lg:grid")}>
        <div className="rounded-xl border bg-card px-3.5 py-3 sm:px-4">
          <p className="text-xs text-muted-foreground">{text("activeMetric")}</p>
          <p className="mt-1 text-xl font-semibold tabular-nums">{activeCount ?? "—"}</p>
          <p className="mt-2 text-xs text-muted-foreground">{text("activeHint")}</p>
        </div>
        <div className="rounded-xl border bg-card px-3.5 py-3 sm:px-4">
          <p className="text-xs text-muted-foreground">{text("archived")}</p>
          <p className="mt-1 text-xl font-semibold tabular-nums">{archivedCount ?? "—"}</p>
          <p className="mt-2 text-xs text-muted-foreground">{text("archivedHint")}</p>
        </div>
        <div className="col-span-2 rounded-xl border bg-card px-3.5 py-3 sm:col-span-1 sm:px-4">
          <p className="text-xs text-muted-foreground">{text("capacity")}</p>
          <p className="mt-1 text-xl font-semibold tabular-nums">
            {usage ? capacity > 0 && capacity < 0.1 ? "<0.1%" : capacity.toFixed(1) + "%" : "—"}
          </p>
          <div role="progressbar" aria-label={text("capacity")} aria-valuenow={usage ? capacity : undefined}
            className="mt-2 h-1.5 overflow-hidden rounded-full bg-muted">
            <div className="h-full rounded-full bg-primary transition-[width] duration-500 ease-out motion-reduce:transition-none"
              style={{ width: capacity + "%", minWidth: capacity > 0 ? 2 : 0 }} />
          </div>
          <p className="mt-1.5 text-xs text-muted-foreground">{usage
            ? formatBytes(usage.activeBytes) + " / " + formatBytes(usage.activeLimitBytes) : text("capacityHint")}</p>
        </div>
      </div>}
      {workspaceId && <div className={cn("flex flex-wrap items-center justify-between gap-2", detailTarget && "hidden lg:flex")}>
        <form className="flex min-w-48 flex-1 gap-2" onSubmit={(event) => {
          event.preventDefault();
          if (query === searchInput.trim()) setListReload((value) => value + 1);
          else setQuery(searchInput.trim());
        }}>
          <div className="relative min-w-0 flex-1">
            <Search size={15} aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
            <Input aria-label={text("search")} placeholder={text("search")} className="h-9 pl-8"
              value={searchInput} onChange={(event) => setSearchInput(event.target.value)} maxLength={200} />
          </div>
          <Button type="submit" size="sm" variant="outline" className="h-9">{text("searchAction")}</Button>
        </form>
        <SegmentedControl<ProjectDocumentStatus> ariaLabel={text("status")} value={status}
          options={[
            { value: "active", label: <>{text("activeMetric")} {activeCount !== undefined && <span className="ml-1 text-muted-foreground">{activeCount}</span>}</> },
            { value: "archived", label: <>{text("archived")} {archivedCount !== undefined && <span className="ml-1 text-muted-foreground">{archivedCount}</span>}</> },
          ]}
          className="rounded-control"
          itemClassName="rounded-control"
          onChange={(next) => {
            if (status === next || !canLeaveEditor()) return;
            clearSelection();
            setStatus(next);
          }} />
      </div>}
      {writeNotice && <p role="status" className="text-xs text-muted-foreground">{text(
        detailError || listError ? writeNotice + "RefreshFailed" : writeNotice,
      )}</p>}
      {!edit && feedback}
      {workspaceId && <div className="grid min-w-0 items-stretch gap-3 lg:grid-cols-[minmax(15rem,0.85fr)_minmax(0,3fr)]">
        <div className={cn("min-w-0 rounded-xl border bg-card", detailTarget && "hidden lg:block")}>
          <div className="flex justify-between gap-2 border-b px-3.5 py-3 text-xs text-muted-foreground">
            <span>{text(status === "active" ? "activeDirectory" : "archiveDirectory")}</span>
            <span className="tabular-nums">{count ?? "—"}</span>
          </div>
          <div className="max-h-[55vh] overflow-y-auto p-1.5">
            {listError && <p role="alert" className="p-3 text-sm text-destructive">{listError}</p>}
            {data?.items.map((item, index) => (
              <button type="button" key={item.id} disabled={saving} onClick={() => open(item)}
                data-testid="project-document-list-item"
                aria-current={item.id === selected?.id || undefined}
                className="group relative mb-0.5 block w-full min-w-0 rounded-lg border border-transparent p-2.5 text-left transition-[transform,background-color,border-color,box-shadow] duration-200 ease-out hover:translate-x-0.5 hover:border-border/70 hover:bg-muted/60 hover:shadow-sm aria-[current=true]:translate-x-0.5 aria-[current=true]:border-primary/15 aria-[current=true]:bg-primary/[0.07] aria-[current=true]:shadow-sm aria-[current=true]:ring-1 aria-[current=true]:ring-inset aria-[current=true]:ring-primary/20 before:absolute before:inset-y-2 before:left-0 before:w-0.5 before:rounded-full before:bg-primary before:opacity-0 before:transition-opacity before:duration-150 hover:before:opacity-70 aria-[current=true]:before:opacity-100 motion-reduce:transition-none motion-reduce:hover:translate-x-0 motion-reduce:aria-[current=true]:translate-x-0">
                <span className="motion-fade-in-up block" style={{ animationDelay: `${Math.min(index * 35, 175)}ms` }}>
                  <span className="flex items-baseline justify-between gap-2">
                    <span className="min-w-0 truncate text-sm font-medium">{item.title}</span>
                    <time className="shrink-0 text-[11px] tabular-nums text-muted-foreground" dateTime={item.updatedAt}>
                      {new Date(item.updatedAt).toLocaleDateString()}
                    </time>
                  </span>
                  {item.description && <span className="mt-1 line-clamp-2 block text-xs leading-relaxed text-muted-foreground">{item.description}</span>}
                  <span className="mt-1.5 block text-[11px] tabular-nums text-muted-foreground">{formatBytes(item.sizeBytes)}</span>
                </span>
              </button>
            ))}
            {listLoading && <p role="status" className="p-3 text-sm text-muted-foreground">{text("loading")}</p>}
            {!listLoading && !listError && !data?.items.length && <p className="p-3 text-sm text-muted-foreground">
              {text(normalizedQuery ? "noMatches" : status === "archived" ? "noArchived" : "noDocuments")}
            </p>}
            {data?.nextCursor && <Button type="button" variant="ghost" disabled={listLoading} className="mt-1 w-full"
              onClick={() => void loadList(data.nextCursor ?? undefined)}>{text("loadMore")}</Button>}
          </div>
        </div>

        <section className={cn("min-w-0 space-y-2", !detailTarget && "hidden lg:block")} aria-label={text("document")}>
          {detailTarget && <Button type="button" variant="ghost" size="sm" className="lg:hidden" disabled={saving}
            onClick={() => { if (canLeaveEditor()) clearSelection(); }}><ChevronLeft size={15} />{text("back")}</Button>}
          {detailLoading && !selected && <p role="status" className="rounded-xl border p-4 text-sm">{text("loading")}</p>}
          {detailError && <Button type="button" variant="outline" onClick={() => {
            if (detailTarget) void loadDetail(detailTarget);
          }}>{text("retryDetail")}</Button>}
          {selected && !detailError && (
            <div key={`${selected.id}:${selected.revision}`}
              className="motion-fade-in-up ms-panel min-w-0 overflow-hidden rounded-xl border bg-card" data-testid="project-document-details">
              <div className="border-b px-4 py-4 sm:px-5">
                <div className="flex flex-col items-start justify-between gap-3 sm:flex-row">
                  <div className="min-w-0 flex-1">
                    <p className="inline-flex rounded-full bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">{text(selected.status)}</p>
                    <h3 className="mt-2 break-words text-xl font-semibold tracking-tight leading-snug">{selected.title}</h3>
                    {selected.description && <p className="mt-1.5 max-w-prose break-words text-sm leading-relaxed text-muted-foreground">{selected.description}</p>}
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {selected.status === "active" && <Button type="button" size="sm" variant="outline" disabled={saving || !!pending || detailLoading}
                      onClick={(event) => {
                        editorTrigger.current = event.currentTarget;
                        setEdit({ base: selected, draft: toDraft(selected) });
                        setError(null);
                      }}>{text("edit")}</Button>}
                    {selected.status === "active" && <Button type="button" size="sm" variant="ghost" disabled={saving || !!pending || detailLoading}
                      onClick={(event) => { confirmTrigger.current = event.currentTarget; setConfirmAction("archive"); }}>
                      <Archive size={14} aria-hidden="true" />{text("archive")}
                    </Button>}
                    <Button type="button" size="sm" variant="ghost" className="text-destructive hover:text-destructive"
                      disabled={saving || !!pending || detailLoading}
                      onClick={(event) => { confirmTrigger.current = event.currentTarget; setConfirmAction("delete"); }}>
                      <Trash2 size={14} aria-hidden="true" />{text("delete")}
                    </Button>
                  </div>
                </div>
                <dl className="mt-4 grid gap-px overflow-hidden rounded-lg bg-border/60 text-xs sm:grid-cols-2">
                  <div className="min-w-0 bg-muted/60 px-3 py-2">
                    <dt className="text-muted-foreground">{text("managedPath")}</dt>
                    <dd className="mt-0.5 truncate font-mono" title={selected.storageRef}>{selected.storageRef ?? "—"}</dd>
                  </div>
                  <div className="min-w-0 bg-muted/60 px-3 py-2">
                    <dt className="text-muted-foreground">{text("hash")}</dt>
                    <dd className="mt-0.5 truncate font-mono" title={selected.contentHash}>{selected.contentHash.slice(0, 12)}</dd>
                  </div>
                  <div className="bg-muted/60 px-3 py-2">
                    <dt className="text-muted-foreground">{text("revisionLabel")}</dt>
                    <dd className="mt-0.5 tabular-nums" aria-label={t("settings.memory.projectDocuments.revision", { version: selected.revision })}>{selected.revision}</dd>
                  </div>
                  <div className="bg-muted/60 px-3 py-2">
                    <dt className="text-muted-foreground">{text("size")}</dt>
                    <dd className="mt-0.5 tabular-nums">{formatBytes(selected.sizeBytes)}</dd>
                  </div>
                </dl>
                {!!selected.sourcePaths?.length && <div className="mt-3 flex flex-wrap items-baseline gap-1.5">
                  <span className="mr-1 text-xs text-muted-foreground">{text("sourcePaths")}</span>
                  {selected.sourcePaths.map((source) => <code className="max-w-full break-all rounded-md bg-muted px-1.5 py-0.5 text-[11px]" key={source}>{source}</code>)}
                </div>}
              </div>
              <div className="min-w-0 px-4 py-4 sm:px-5"><ProjectDocumentPreview content={selected.content} /></div>
              <footer className="flex items-center justify-between gap-2 border-t px-3 py-2">
                <span className="text-[11px] text-muted-foreground">
                  {text("revisionLabel")} {selected.revision} · {formatBytes(selected.sizeBytes)}
                </span>
                <Button type="button" size="sm" variant="ghost" onClick={() => void copy(selected.content)}>
                  <Copy size={13} aria-hidden="true" />{text("copy")}
                </Button>
              </footer>
            </div>
          )}
          {!detailTarget && <div className="motion-fade-in-up flex min-h-32 items-center justify-center gap-2 rounded-xl border border-dashed text-sm text-muted-foreground">
            <FileText size={16} aria-hidden="true" />{text("chooseDocument")}
          </div>}
        </section>
      </div>}
      <Dialog open={!!edit} onOpenChange={(open) => { if (!open) cancelEdit(); }}>
        {edit && (
          <DialogContent className="relative flex max-h-[min(94dvh,54rem)] min-w-0 max-w-[44rem] flex-col gap-0 overflow-hidden bg-card p-0"
            onCloseAutoFocus={(event) => {
              if (editorTrigger.current?.isConnected) {
                event.preventDefault();
                editorTrigger.current.focus();
              }
            }}>
            <DialogHeader className="shrink-0 px-5 pb-2 pt-5 pr-12 text-left sm:px-6 sm:pr-12">
              <DialogTitle className="text-base">{text(edit.base ? "editor" : "newTitle")}</DialogTitle>
              <DialogDescription className="truncate text-xs">
                {edit.base?.title || workspaces?.find(({ id }) => id === workspaceId)?.name}
              </DialogDescription>
            </DialogHeader>
            <ProjectDocumentEditor draft={edit.draft} disabled={saving || !!pending}
              blockSave={!!currentRevision} maxBytes={usage?.maxDocumentBytes ?? 256 * 1024}
              onChange={(draft) => setEdit({ ...edit, draft })} onSave={saveDraft} onCancel={cancelEdit}
              feedback={<div className="space-y-3">
                {feedback}
                {(currentRevision || pending) && <Button type="button" size="sm" variant="outline"
                  onClick={() => void copy(edit.draft.content)}>{text("copyDraft")}</Button>}
                {currentRevision && <div className="flex flex-wrap gap-2">
                  <Button type="button" size="sm" variant="outline" onClick={() => {
                    setSelected(currentRevision);
                    setEdit(currentRevision.status === "active" ? { base: currentRevision, draft: toDraft(currentRevision) } : null);
                    setCurrentRevision(null);
                    setError(null);
                  }}>{text("loadLatest")}</Button>
                  {currentRevision.status === "active" && <Button type="button" size="sm" variant="outline" onClick={() => {
                    setSelected(currentRevision);
                    setEdit({ base: currentRevision, draft: edit.draft });
                    setCurrentRevision(null);
                    setError(null);
                  }}>{text("keepDraft")}</Button>}
                  <details className="w-full rounded-control border p-3">
                    <summary>{text("serverVersion")}</summary>
                    <ProjectDocumentPreview content={currentRevision.content} />
                  </details>
                </div>}
              </div>} />
          </DialogContent>
        )}
      </Dialog>
      <AlertDialog open={confirmAction !== null} onOpenChange={(open) => { if (!open) setConfirmAction(null); }}>
        <AlertDialogContent onCloseAutoFocus={(event) => {
          if (confirmTrigger.current?.isConnected) {
            event.preventDefault();
            confirmTrigger.current.focus();
          }
        }}>
          <AlertDialogHeader>
            <AlertDialogTitle>{t(`settings.memory.projectDocuments.${confirmAction ?? "archive"}Title`, { title: selected?.title ?? "" })}</AlertDialogTitle>
            <AlertDialogDescription>{text(`${confirmAction ?? "archive"}Help`)}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{text("cancel")}</AlertDialogCancel>
            <AlertDialogAction className={confirmAction === "delete" ? buttonVariants({ variant: "destructive" }) : undefined}
              onClick={() => {
              if (!selected || !confirmAction) return;
              void submit({ started: Date.now(), action: confirmAction, payload: {
                workspaceId, id: selected.id, expectedRevision: selected.revision, requestId: crypto.randomUUID(),
              } });
            }}>{text(confirmAction ?? "archive")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
