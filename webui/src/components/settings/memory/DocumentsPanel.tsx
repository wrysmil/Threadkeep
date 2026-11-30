import { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  Archive,
  Download,
  FileText,
  Loader2,
  Plus,
  RotateCcw,
  Search,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  archiveProjectDocument,
  createProjectDocument,
  exportProjectDocument,
  fetchProjectDocument,
  listProjectDocuments,
  restoreProjectDocument,
  updateProjectDocument,
} from "@/lib/api";
import type {
  ProjectDocumentPayload,
  ProjectDocumentVersionPayload,
} from "@/lib/types";
import { notifySaveFailed, notifySaved } from "@/lib/save-feedback";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";

const FIELD_CLASS = cn(
  "border-border/45 bg-settings-surface transition-colors hover:border-border/70 focus-visible:bg-background",
);

const SEARCH_DEBOUNCE_MS = 250;

type StatusFilter = "all" | "active" | "archived";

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

export function DocumentsPanel() {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });
  const { client, token } = useClient();
  const [documents, setDocuments] = useState<ProjectDocumentPayload[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [title, setTitle] = useState("");
  const [summary, setSummary] = useState("");
  const [body, setBody] = useState("");
  const [creating, setCreating] = useState(false);
  const [selected, setSelected] = useState<ProjectDocumentPayload | null>(null);
  const [versions, setVersions] = useState<ProjectDocumentVersionPayload[]>([]);
  const [exportMarkdown, setExportMarkdown] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  // 搜索做 250ms 防抖，避免每次按键都打后端。
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(query.trim());
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [query]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await listProjectDocuments(token, {
        q: debouncedQuery || undefined,
        status: statusFilter === "all" ? undefined : statusFilter,
      });
      setDocuments(result.documents);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setLoading(false);
    }
  }, [token, debouncedQuery, statusFilter]);

  useEffect(() => {
    void load();
  }, [load]);

  const open = async (document: ProjectDocumentPayload) => {
    setBusyId(document.id);
    setError(null);
    setExportMarkdown(null);
    try {
      const detail = await fetchProjectDocument(token, document.id);
      setSelected(detail.document);
      setVersions(detail.versions);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusyId(null);
    }
  };

  const create = async () => {
    const clean = title.trim();
    if (!clean || creating) return;
    setCreating(true);
    setError(null);
    try {
      await createProjectDocument(client, {
        title: clean,
        summary: summary.trim(),
        body,
      });
      setTitle("");
      setSummary("");
      setBody("");
      notifySaved();
      await load();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setCreating(false);
    }
  };

  const toggleStatus = async (document: ProjectDocumentPayload) => {
    setBusyId(document.id);
    setError(null);
    try {
      if (document.status === "active") {
        await archiveProjectDocument(client, document.id, document.version);
      } else {
        await restoreProjectDocument(client, document.id, document.version);
      }
      notifySaved();
      setSelected(null);
      setVersions([]);
      setExportMarkdown(null);
      await load();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      notifySaveFailed(message);
    } finally {
      setBusyId(null);
    }
  };

  const saveSelected = async () => {
    if (!selected) return;
    setBusyId(selected.id);
    setError(null);
    setExportMarkdown(null);
    try {
      const result = await updateProjectDocument(client, selected.id, {
        expected_version: selected.version,
        title: selected.title,
        summary: selected.summary,
        body: selected.body,
      });
      // 重新拉取详情，用后端的真实版本记录刷新历史，避免前端伪造版本行。
      const detail = await fetchProjectDocument(token, result.document.id);
      setSelected(detail.document);
      setVersions(detail.versions);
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

  const exportSelected = async () => {
    if (!selected) return;
    setBusyId(selected.id);
    setError(null);
    try {
      const result = await exportProjectDocument(token, selected.id);
      setExportMarkdown(result.markdown);
      if (
        typeof URL !== "undefined"
        && typeof URL.createObjectURL === "function"
        && typeof Blob !== "undefined"
      ) {
        const blob = new Blob([result.markdown], { type: "text/markdown;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = `${selected.title || "document"}.md`;
        anchor.click();
        URL.revokeObjectURL(url);
      }
      notifySaved();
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
        <div className="mb-2 flex items-center gap-2 text-sm font-medium">
          <Plus className="h-4 w-4" />
          {tx("settings.memory.documents.createTitle", "新建项目档案")}
        </div>
        <div className="flex flex-col gap-2">
          <Input
            aria-label={tx("settings.memory.documents.title", "档案标题")}
            placeholder={tx("settings.memory.documents.titlePlaceholder", "给这份档案起个标题")}
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            className={FIELD_CLASS}
          />
          <Input
            aria-label={tx("settings.memory.documents.summary", "档案摘要")}
            placeholder={tx("settings.memory.documents.summaryPlaceholder", "一句话摘要（可选）")}
            value={summary}
            onChange={(event) => setSummary(event.target.value)}
            className={FIELD_CLASS}
          />
          <Textarea
            aria-label={tx("settings.memory.documents.body", "档案正文")}
            placeholder={tx("settings.memory.documents.bodyPlaceholder", "Markdown 正文")}
            value={body}
            onChange={(event) => setBody(event.target.value)}
            rows={4}
            className={FIELD_CLASS}
          />
          <div className="flex justify-end">
            <Button size="sm" disabled={creating || !title.trim()} onClick={() => void create()}>
              {creating ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
              {tx("settings.memory.documents.create", "创建档案")}
            </Button>
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="flex min-w-[220px] flex-1 items-center gap-2">
          <Search className="h-4 w-4 text-muted-foreground" />
          <Input
            aria-label={tx("settings.memory.documents.search", "搜索档案")}
            placeholder={tx("settings.memory.documents.searchPlaceholder", "按标题或正文搜索")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            className={FIELD_CLASS}
          />
        </div>
        <select
          aria-label={tx("settings.memory.documents.statusFilter", "档案状态")}
          value={statusFilter}
          onChange={(event) => setStatusFilter(event.target.value as StatusFilter)}
          className={cn(
            "h-9 rounded-md border border-border/45 bg-settings-surface px-2 text-[12px] text-foreground",
          )}
        >
          <option value="all">{tx("settings.memory.documents.statusAll", "全部")}</option>
          <option value="active">{tx("settings.memory.documents.statusActive", "生效中")}</option>
          <option value="archived">{tx("settings.memory.documents.statusArchived", "已归档")}</option>
        </select>
      </div>

      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}

      {loading ? (
        <p className="flex items-center gap-2 text-xs text-muted-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          {tx("settings.memory.documents.loading", "加载中…")}
        </p>
      ) : documents.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          {tx("settings.memory.documents.empty", "还没有项目档案。")}
        </p>
      ) : (
        <ul className="flex flex-col gap-1.5">
          {documents.map((document) => (
            <li key={document.id}>
              <div className="flex items-start justify-between gap-2 rounded-md border border-border/40 px-3 py-2">
                <button
                  type="button"
                  className="flex min-w-0 flex-1 flex-col items-start gap-0.5 text-left"
                  onClick={() => void open(document)}
                >
                  <span className="flex items-center gap-1.5 text-sm font-medium">
                    <FileText className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                    <span className="truncate">{document.title}</span>
                    <Chip>v{document.version}</Chip>
                    {document.status === "archived" ? (
                      <Chip muted>{tx("settings.memory.documents.archived", "已归档")}</Chip>
                    ) : null}
                  </span>
                  {document.summary ? (
                    <span className="line-clamp-1 text-xs text-muted-foreground">
                      {document.summary}
                    </span>
                  ) : null}
                </button>
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={
                    document.status === "active"
                      ? tx("settings.memory.documents.archive", "归档档案")
                      : tx("settings.memory.documents.restore", "恢复档案")
                  }
                  disabled={busyId === document.id}
                  onClick={() => void toggleStatus(document)}
                >
                  {document.status === "active" ? (
                    <Archive className="h-4 w-4" />
                  ) : (
                    <RotateCcw className="h-4 w-4" />
                  )}
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {selected ? (
        <div
          className="rounded-lg border border-border/45 bg-settings-surface p-3"
          data-testid="document-editor"
        >
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="text-sm font-medium">
              {tx("settings.memory.documents.editTitle", "编辑档案")} · v{selected.version}
            </span>
            <div className="flex items-center gap-1">
              <Button
                size="sm"
                variant="outline"
                data-testid="document-export"
                disabled={busyId === selected.id}
                onClick={() => void exportSelected()}
              >
                <Download className="mr-1 h-3.5 w-3.5" aria-hidden />
                {tx("settings.memory.documents.export", "导出 Markdown")}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSelected(null)}>
                {tx("settings.memory.documents.close", "关闭")}
              </Button>
            </div>
          </div>
          <div className="flex flex-col gap-2">
            <Input
              aria-label={tx("settings.memory.documents.editTitleLabel", "编辑标题")}
              value={selected.title}
              onChange={(event) => setSelected({ ...selected, title: event.target.value })}
              className={FIELD_CLASS}
            />
            <Textarea
              aria-label={tx("settings.memory.documents.editBodyLabel", "编辑正文")}
              rows={6}
              value={selected.body}
              onChange={(event) => setSelected({ ...selected, body: event.target.value })}
              className={FIELD_CLASS}
            />
            {selected.source_session_id || selected.source_turn_id ? (
              <div
                data-testid="document-source"
                className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted-foreground"
              >
                {selected.source_session_id ? (
                  <span>
                    {tx("settings.memory.documents.sourceSession", "来源会话")}：
                    {selected.source_session_id}
                  </span>
                ) : null}
                {selected.source_turn_id ? (
                  <span>
                    {tx("settings.memory.documents.sourceTurn", "来源回合")}：
                    {selected.source_turn_id}
                  </span>
                ) : null}
              </div>
            ) : null}
            <div className="flex items-center justify-between">
              <span className="text-xs text-muted-foreground">
                {t("settings.memory.documents.versionCount", {
                  count: versions.length,
                  defaultValue: "共 {{count}} 个版本",
                })}
              </span>
              <Button
                size="sm"
                disabled={busyId === selected.id}
                onClick={() => void saveSelected()}
              >
                {tx("settings.memory.documents.saveVersion", "保存为新版本")}
              </Button>
            </div>

            {versions.length > 0 ? (
              <div data-testid="document-version-list">
                <p className="mb-1 text-[11px] font-medium text-muted-foreground">
                  {tx("settings.memory.documents.versionHistory", "版本历史")}
                </p>
                <ul className="flex max-h-56 flex-col gap-1 overflow-auto">
                  {versions.map((version) => (
                    <li
                      key={version.id}
                      className="rounded border border-border/40 px-2 py-1.5 text-[11px]"
                    >
                      <div className="flex flex-wrap items-center gap-x-2 text-muted-foreground">
                        <span className="font-medium text-foreground">v{version.version}</span>
                        <span>{version.author || "manual"}</span>
                        {version.note ? <span>· {version.note}</span> : null}
                        <span className="ml-auto">{version.created_at}</span>
                      </div>
                      <p className="mt-1 line-clamp-2 whitespace-pre-wrap text-muted-foreground">
                        {version.body || version.summary || "—"}
                      </p>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            {exportMarkdown !== null ? (
              <div
                data-testid="document-export-receipt"
                className="rounded border border-border/50 bg-muted/30 px-2 py-1.5"
              >
                <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                  <span>{tx("settings.memory.documents.exportReady", "已生成 Markdown")}</span>
                  <button
                    type="button"
                    className="hover:text-foreground"
                    onClick={() => setExportMarkdown(null)}
                  >
                    {tx("settings.memory.documents.close", "关闭")}
                  </button>
                </div>
                <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words text-[11px] text-muted-foreground">
                  {exportMarkdown}
                </pre>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
