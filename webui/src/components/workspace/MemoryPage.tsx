import { useTranslation } from "react-i18next";

import { MemorySection } from "@/components/settings/memory/MemorySection";

/**
 * 独立的「记忆」页（从侧栏直接进入，不经设置）。
 * 记忆已固定为常开，因此这里不再接收设置快照，也不提供总开关。
 */
export function MemoryPage() {
  const { t } = useTranslation();

  return (
    <div className="assistant-page [&:has([data-testid=project-documents-view])]:max-w-[1600px] [&:has([data-testid=semantic-memory-view])]:max-w-[1480px]">
      <h1 className="assistant-page-heading mb-2">
        {t("settings.memory.pageEyebrow", { defaultValue: "Memory center" })}
      </h1>
      <p className="mb-4 text-sm text-muted-foreground">{t("settings.memory.pageSubtitle")}</p>
      <MemorySection />
    </div>
  );
}
