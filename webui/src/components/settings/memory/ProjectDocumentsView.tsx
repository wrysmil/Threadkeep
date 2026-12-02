import { useCallback, useEffect, useRef, useState } from "react";
import { FileText, Plus, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ApiError, archiveProjectDocument, createProjectDocument, fetchProjectDocument,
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
  | { action: "archive"; payload: ProjectDocumentArchiveInput }
);
type EditSession = { base: ProjectDocumentDetail | null; draft: ProjectDocumentDraft };
const EMPTY_DRAFT = { title: "", description: "", content: "" };
const IDEMPOTENCY_WINDOW_MS = 24 * 60 * 60 * 1000;

function toDraft(document: ProjectDocumentDetail): ProjectDocumentDraft {
  return { title: document.title, description: document.description, content: document.content };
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
  const [list, setList] = useState<{ key: string; data: ProjectDocumentListPayload } | null>(null);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState("");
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
  const [saved, setSaved] = useState(false);
  const [confirmArchive, setConfirmArchive] = useState(false);
  const busy = useRef(false);
  const listAbort = useRef<AbortController | null>(null);
  const detailAbort = useRef<AbortController | null>(null);
  const normalizedQuery = query.trim();
  const listKey = JSON.stringify([workspaceId, status, normalizedQuery]);
  const data = list?.key === listKey ? list.data : null;
  const originalDraft = edit?.base ? toDraft(edit.base) : EMPTY_DRAFT;
  const dirty = !!edit && (edit.draft.title !== originalDraft.title
    || edit.draft.description !== originalDraft.description || edit.draft.content !== originalDraft.content);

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
          if (!cursor || previous?.key !== listKey) return { key: listKey, data: page };
          const known = new Set(previous.data.items.map(({ id }) => id));
          return {
            key: listKey,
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
    const timer = window.setTimeout(() => void loadList(), normalizedQuery ? 250 : 0);
    return () => {
      window.clearTimeout(timer);
      listAbort.current?.abort();
    };
  }, [loadList, listReload, normalizedQuery, workspaceId]);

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
    setSaved(false);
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
    setSaved(false);
    try {
      const result = await (write.action === "create" ? createProjectDocument(client, write.payload)
        : write.action === "update" ? updateProjectDocument(client, write.payload)
          : archiveProjectDocument(client, write.payload));
      setPending(null);
      setEdit(null);
      setCurrentRevision(null);
      setSaved(true);
      setSelected(null);
      setStatus(result.document.status);
      setQuery("");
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
    const payload = { ...edit.draft, workspaceId, requestId: crypto.randomUUID() };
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

  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="project-documents-view">
      <div className="flex flex-wrap items-end gap-2">
        <label className="min-w-40 flex-1 text-sm font-medium">{text("project")}
          <select className="block h-9 w-full rounded-control border border-input bg-background px-2"
            value={workspaceId} disabled={saving || !workspaces?.length} onChange={(event) => {
              if (!canLeaveEditor()) return;
              clearSelection();
              setWorkspaceId(event.target.value);
              setStatus("active");
              setQuery("");
            }}>
            <option value="">{text("choose")}</option>
            {workspaces?.map(({ id, name }) => (
              <option key={id} value={id}>
                {workspaces.filter((project) => project.name === name).length > 1 ? `${name} · ${id.slice(0, 8)}` : name}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm font-medium">{text("status")}
          <select className="block h-9 rounded-control border border-input bg-background px-2"
            value={status} disabled={!workspaceId || saving} onChange={(event) => {
              if (!canLeaveEditor()) return;
              clearSelection();
              setStatus(event.target.value as ProjectDocumentStatus);
            }}>
            <option value="active">{text("active")}</option>
            <option value="archived">{text("archived")}</option>
          </select>
        </label>
        <Button type="button" disabled={!workspaceId || saving} onClick={() => {
          if (!canLeaveEditor()) return;
          clearSelection();
          setEdit({ base: null, draft: EMPTY_DRAFT });
        }}><Plus size={16} aria-hidden="true" />{text("new")}</Button>
        <Button type="button" variant="outline" size="icon" aria-label={text("refresh")} disabled={saving}
          onClick={() => { setWorkspaceReload((value) => value + 1); setListReload((value) => value + 1); }}>
          <RefreshCw size={16} aria-hidden="true" />
        </Button>
      </div>
      {workspaceError && <p role="alert" className="text-sm text-destructive">{text("workspaceError")}</p>}
      {workspaceId ? <Input aria-label={text("search")} placeholder={text("search")}
        value={query} onChange={(event) => setQuery(event.target.value)} /> : (
        <p className="text-sm text-muted-foreground">{text(workspaces?.length === 0 ? "noProjects" : "choose")}</p>
      )}
      {data?.usage && <p className="text-xs text-muted-foreground">
        {t("settings.memory.projectDocuments.usage", {
          count: data.usage.activeCount, countLimit: data.usage.activeCountLimit,
          kib: Math.ceil(data.usage.activeBytes / 1024), limit: data.usage.activeLimitBytes / 1024,
        })}
      </p>}
      {saved && <p role="status" className="text-sm">{text(detailError || listError ? "savedRefreshFailed" : "saved")}</p>}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {pending && <Button type="button" variant="outline" className="self-start" disabled={saving}
        onClick={() => void submit(pending)}>{text("retryWrite")}</Button>}
      {workspaceId && <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(12rem,0.8fr)_minmax(0,1.5fr)]">
        <div className={cn("min-w-0 divide-y divide-border/60 rounded-control border", (edit || detailTarget) && "hidden lg:block")}>
          {listError && <p role="alert" className="p-3 text-sm text-destructive">{listError}</p>}
          {data?.items.map((item) => (
            <button type="button" key={item.id} disabled={saving} onClick={() => open(item)}
              aria-current={item.id === selected?.id || undefined}
              className="flex w-full min-w-0 items-start gap-2 p-3 text-left hover:bg-muted/40 aria-[current=true]:bg-muted/60">
              <FileText size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span className="min-w-0">
                <span className="block truncate text-sm font-medium">{item.title}</span>
                {item.description && <span className="block truncate text-xs text-muted-foreground">{item.description}</span>}
                <span className="block text-xs text-muted-foreground">
                  {text(item.status)} · <time dateTime={item.updatedAt}>{new Date(item.updatedAt).toLocaleDateString()}</time>
                </span>
              </span>
            </button>
          ))}
          {listLoading && <p role="status" className="p-3 text-sm text-muted-foreground">{text("loading")}</p>}
          {!listLoading && !listError && !data?.items.length && <p className="p-4 text-sm text-muted-foreground">
            {text(normalizedQuery ? "noMatches" : status === "archived" ? "noArchived" : "noDocuments")}
          </p>}
          {data?.nextCursor && <Button type="button" variant="ghost" disabled={listLoading}
            onClick={() => void loadList(data.nextCursor ?? undefined)}>{text("loadMore")}</Button>}
        </div>
        <section className="min-w-0 space-y-3" aria-label={text("document")}>
          {(edit || detailTarget) && <Button type="button" variant="ghost" size="sm" disabled={saving}
            onClick={() => { if (canLeaveEditor()) clearSelection(); }}>{text("back")}</Button>}
          {edit && <ProjectDocumentEditor draft={edit.draft} disabled={saving || !!pending}
            blockSave={!!currentRevision} maxBytes={data?.usage?.maxDocumentBytes ?? 256 * 1024}
            onChange={(draft) => setEdit({ ...edit, draft })} onSave={saveDraft}
            onCancel={() => { if (canLeaveEditor()) setEdit(null); }} />}
          {edit && (currentRevision || pending) && <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" onClick={() => void copy(edit.draft.content)}>{text("copyDraft")}</Button>
            {currentRevision && <>
              <Button type="button" variant="outline" onClick={() => {
                setSelected(currentRevision);
                setEdit(currentRevision.status === "active" ? { base: currentRevision, draft: toDraft(currentRevision) } : null);
                setCurrentRevision(null);
                setError(null);
              }}>{text("loadLatest")}</Button>
              {currentRevision.status === "active" && <Button type="button" variant="outline" onClick={() => {
                setSelected(currentRevision);
                setEdit({ base: currentRevision, draft: edit.draft });
                setCurrentRevision(null);
                setError(null);
              }}>{text("keepDraft")}</Button>}
              <details className="w-full rounded-control border p-3">
                <summary>{text("serverVersion")}</summary>
                <ProjectDocumentPreview content={currentRevision.content} />
              </details>
            </>}
          </div>}
          {!edit && detailLoading && <p role="status">{text("loading")}</p>}
          {!edit && detailError && <Button type="button" variant="outline" onClick={() => {
            if (detailTarget) void loadDetail(detailTarget);
          }}>{text("retryDetail")}</Button>}
          {!edit && selected && !detailLoading && !detailError && <>
            <h3 className="break-words text-lg font-semibold">{selected.title}</h3>
            {selected.description && <p className="break-words text-sm text-muted-foreground">{selected.description}</p>}
            <p className="text-xs text-muted-foreground">{text(selected.status)} · {t("settings.memory.projectDocuments.revision", { version: selected.revision })}</p>
            <ProjectDocumentPreview content={selected.content} />
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" onClick={() => void copy(selected.content)}>{text("copy")}</Button>
              {selected.status === "active" && <>
                <Button type="button" variant="outline" disabled={saving || !!pending}
                  onClick={() => { setEdit({ base: selected, draft: toDraft(selected) }); setError(null); }}>{text("edit")}</Button>
                <Button type="button" variant="outline" disabled={saving || !!pending}
                  onClick={() => setConfirmArchive(true)}>{text("archive")}</Button>
              </>}
            </div>
          </>}
          {!edit && !detailTarget && <p className="hidden text-sm text-muted-foreground lg:block">{text("chooseDocument")}</p>}
        </section>
      </div>}
      <AlertDialog open={confirmArchive} onOpenChange={setConfirmArchive}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("settings.memory.projectDocuments.archiveTitle", { title: selected?.title ?? "" })}</AlertDialogTitle>
            <AlertDialogDescription>{text("archiveHelp")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{text("cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={() => {
              if (!selected) return;
              void submit({ started: Date.now(), action: "archive", payload: {
                workspaceId, id: selected.id, expectedRevision: selected.revision, requestId: crypto.randomUUID(),
              } });
            }}>{text("archive")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
