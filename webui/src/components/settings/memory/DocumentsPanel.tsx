import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Archive, FileText, Loader2, Plus, RotateCcw, Search } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  archiveProjectDocument,
  createProjectDocument,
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
  const [title, setTitle] = useState("");
  const [summary, setSummary] = useState("");
  const [body, setBody] = useState("");
  const [creating, setCreating] = useState(false);
  const [selected, setSelected] = useState<ProjectDocumentPayload | null>(null);
  const [versions, setVersions] = useState<ProjectDocumentVersionPayload[]>([]);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await listProjectDocuments(token, {
        q: query.trim() || undefined,
      });
      setDocuments(result.documents);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setLoading(false);
    }
  }, [token, query]);

  useEffect(() => {
    void load();
  }, [load]);

  const open = async (document: ProjectDocumentPayload) => {
    setBusyId(document.id);
    setError(null);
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
    try {
      const result = await updateProjectDocument(client, selected.id, {
        expected_version: selected.version,
        title: selected.title,
        summary: selected.summary,
        body: selected.body,
      });
      setSelected(result.document);
      setVersions([
        {
          id: `${result.document.id}:${result.document.version}`,
          document_id: result.document.id,
          version: result.document.version,
          title: result.document.title,
          summary: result.document.summary,
          body: result.document.body,
          author: "manual",
          note: "编辑",
          created_at: result.document.updated_at,
        },
        ...versions,
      ]);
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

      <div className="flex items-center gap-2">
        <Search className="h-4 w-4 text-muted-foreground" />
        <Input
          aria-label={tx("settings.memory.documents.search", "搜索档案")}
          placeholder={tx("settings.memory.documents.searchPlaceholder", "按标题或正文搜索")}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          className={FIELD_CLASS}
        />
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
          <div className="mb-2 flex items-center justify-between">
            <span className="text-sm font-medium">
              {tx("settings.memory.documents.editTitle", "编辑档案")} · v{selected.version}
            </span>
            <Button size="sm" variant="ghost" onClick={() => setSelected(null)}>
              {tx("settings.memory.documents.close", "关闭")}
            </Button>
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
          </div>
        </div>
      ) : null}
    </div>
  );
}
