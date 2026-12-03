import { lazy, Suspense, useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";

export interface ProjectDocumentDraft {
  title: string;
  description: string;
  content: string;
  sourcePathText: string;
}

const DocumentMarkdownRenderer = lazy(() => import("@/components/MarkdownTextRenderer")
  .then(({ DocumentMarkdownRenderer: renderer }) => ({ default: renderer })));

export function ProjectDocumentPreview({ content }: { content: string }) {
  const { t } = useTranslation();
  return (
    <article className="prose prose-sm max-w-none overflow-x-auto break-words prose-headings:tracking-tight prose-h1:text-xl prose-h2:text-lg dark:prose-invert">
      {content.trim() ? (
        <Suspense fallback={<p role="status">{t("settings.memory.projectDocuments.loading")}</p>}>
          <DocumentMarkdownRenderer content={content} />
        </Suspense>
      ) : <p>{t("settings.memory.projectDocuments.noPreview")}</p>}
    </article>
  );
}

export function ProjectDocumentEditor({
  draft, onChange, onSave, onCancel, disabled, blockSave, maxBytes, feedback,
}: {
  draft: ProjectDocumentDraft;
  onChange: (draft: ProjectDocumentDraft) => void;
  onSave: () => void;
  onCancel: () => void;
  disabled: boolean;
  blockSave: boolean;
  maxBytes: number;
  feedback?: React.ReactNode;
}) {
  const { t } = useTranslation();
  const text = (key: string) => t(`settings.memory.projectDocuments.${key}`);
  const [preview, setPreview] = useState(false);
  const bytes = new TextEncoder().encode(draft.content.replace(/\r\n?/g, "\n")).length;
  const invalid = !draft.title.trim() || [...draft.title.trim()].length > 120
    || [...draft.description.trim()].length > 500 || !draft.content.trim()
    || bytes > maxBytes || draft.content.includes("\0") || /[\uD800-\uDFFF]/u.test(draft.content);

  return (
    <form className="flex min-h-0 min-w-0 flex-col" aria-label={text("editor")}
      onSubmit={(event) => {
        event.preventDefault();
        if (!invalid && !disabled && !blockSave) onSave();
      }}
    >
      <div className="min-h-0 space-y-4 overflow-y-auto px-5 pb-5 pt-2 sm:px-6">
        <div className="grid gap-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <label className="grid gap-1.5 text-xs text-muted-foreground">{text("title")}
            <Input autoFocus value={draft.title} disabled={disabled} required className="text-foreground"
              onChange={(event) => onChange({ ...draft, title: event.target.value })} />
          </label>
          <label className="grid gap-1.5 text-xs text-muted-foreground">{text("description")}
            <Input value={draft.description} disabled={disabled} className="text-foreground"
              onChange={(event) => onChange({ ...draft, description: event.target.value })} />
          </label>
        </div>
        <label className="grid gap-1.5 text-xs text-muted-foreground">{text("sourcePaths")}
          <Textarea aria-label={text("sourcePaths")} placeholder={text("sourcePlaceholder")} value={draft.sourcePathText}
            disabled={disabled} rows={2} className="min-h-14 resize-y font-mono text-xs text-foreground"
            onChange={(event) => onChange({ ...draft, sourcePathText: event.target.value })} />
        </label>
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground">{text("markdown")}</span>
            <div className="flex items-center gap-1 rounded-control bg-muted/65 p-0.5">
              <Button type="button" size="sm" variant={preview ? "ghost" : "secondary"} className="h-7"
                aria-pressed={!preview} onClick={() => setPreview(false)}>{text("editMarkdown")}</Button>
              <Button type="button" size="sm" variant={preview ? "secondary" : "ghost"} className="h-7"
                aria-pressed={preview} onClick={() => setPreview(true)}>{text("preview")}</Button>
            </div>
          </div>
          <div key={preview ? "preview" : "edit"} className="motion-fade-in-up">
            {preview ? (
              <div className="min-h-52 rounded-control border p-3"><ProjectDocumentPreview content={draft.content} /></div>
            ) : (
              <Textarea aria-label={text("markdown")} value={draft.content} disabled={disabled}
                className="min-h-[min(42vh,26rem)] resize-y font-mono text-sm leading-relaxed"
                onChange={(event) => onChange({ ...draft, content: event.target.value })} />
            )}
          </div>
        </div>
        {feedback}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t bg-card px-5 py-3 sm:px-6">
        <span className={bytes > maxBytes ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
          {t("settings.memory.projectDocuments.bodyUsage", { bytes, limit: maxBytes })}
        </span>
        <div className="ml-auto flex gap-2">
          <Button type="button" size="sm" variant="outline" onClick={onCancel}>{text("cancel")}</Button>
          <Button type="submit" size="sm" disabled={disabled || blockSave || invalid}>{text("save")}</Button>
        </div>
      </div>
    </form>
  );
}
