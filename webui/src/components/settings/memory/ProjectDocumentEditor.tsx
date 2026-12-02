import { useState } from "react";
import { useTranslation } from "react-i18next";
import remarkGfm from "remark-gfm";
import { Streamdown, type Components } from "streamdown";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";

export interface ProjectDocumentDraft {
  title: string;
  description: string;
  content: string;
}

const PREVIEW_COMPONENTS: Components = {
  a: ({ children }) => <span>{children}</span>,
  img: ({ alt }) => <span>{alt}</span>,
};
const REMARK_PLUGINS = [remarkGfm];

export function ProjectDocumentPreview({ content }: { content: string }) {
  const { t } = useTranslation();
  return (
    <article className="prose prose-sm max-w-none overflow-x-auto break-words dark:prose-invert">
      {content.trim() ? (
        <Streamdown
          mode="static"
          remarkPlugins={REMARK_PLUGINS}
          rehypePlugins={[]}
          skipHtml
          controls={false}
          urlTransform={() => ""}
          components={PREVIEW_COMPONENTS}
        >
          {content}
        </Streamdown>
      ) : <p>{t("settings.memory.projectDocuments.noPreview")}</p>}
    </article>
  );
}

export function ProjectDocumentEditor({
  draft, onChange, onSave, onCancel, disabled, blockSave, maxBytes,
}: {
  draft: ProjectDocumentDraft;
  onChange: (draft: ProjectDocumentDraft) => void;
  onSave: () => void;
  onCancel: () => void;
  disabled: boolean;
  blockSave: boolean;
  maxBytes: number;
}) {
  const { t } = useTranslation();
  const text = (key: string) => t(`settings.memory.projectDocuments.${key}`);
  const [preview, setPreview] = useState(false);
  const bytes = new TextEncoder().encode(draft.content.replace(/\r\n?/g, "\n")).length;
  const invalid = !draft.title.trim() || [...draft.title.trim()].length > 120
    || [...draft.description.trim()].length > 500 || !draft.content.trim()
    || bytes > maxBytes || /\u0000|[\uD800-\uDFFF]/u.test(draft.content);

  return (
    <form className="flex min-w-0 flex-col gap-3" aria-label={text("editor")}
      onSubmit={(event) => {
        event.preventDefault();
        if (!invalid && !disabled && !blockSave) onSave();
      }}
      onKeyDown={(event) => { if (event.key === "Escape") onCancel(); }}
    >
      <label className="text-sm font-medium">{text("title")}
        <Input autoFocus value={draft.title} disabled={disabled} required
          onChange={(event) => onChange({ ...draft, title: event.target.value })} />
      </label>
      <label className="text-sm font-medium">{text("description")}
        <Input value={draft.description} disabled={disabled}
          onChange={(event) => onChange({ ...draft, description: event.target.value })} />
      </label>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-1">
          <Button type="button" size="sm" variant={preview ? "ghost" : "secondary"}
            aria-pressed={!preview} onClick={() => setPreview(false)}>{text("editMarkdown")}</Button>
          <Button type="button" size="sm" variant={preview ? "secondary" : "ghost"}
            aria-pressed={preview} onClick={() => setPreview(true)}>{text("preview")}</Button>
        </div>
        <span className={bytes > maxBytes ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
          {t("settings.memory.projectDocuments.bodyUsage", { bytes, limit: maxBytes })}
        </span>
      </div>
      {preview ? <ProjectDocumentPreview content={draft.content} /> : (
        <Textarea aria-label={text("markdown")} value={draft.content} disabled={disabled}
          className="min-h-56 font-mono text-sm"
          onChange={(event) => onChange({ ...draft, content: event.target.value })} />
      )}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="ghost" disabled={disabled} onClick={onCancel}>{text("cancel")}</Button>
        <Button type="submit" disabled={disabled || blockSave || invalid}>{text("save")}</Button>
      </div>
    </form>
  );
}
