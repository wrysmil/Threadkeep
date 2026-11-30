import { ClipboardCheck, FlaskConical } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";

/**
 * 「回测」页签：技能配对回测在「技能进化」，完整评测中心在设置 → Evaluation。
 * 这里只做入口聚合，避免再造第二套评测界面。
 */
export function BacktestPanel({ onOpenSkills }: { onOpenSkills: () => void }) {
  const { t } = useTranslation();
  const tx = (key: string, fallback: string) => t(key, { defaultValue: fallback });

  return (
    <section data-testid="memory-backtest-panel" className="space-y-3">
      <div className="rounded-lg border border-border/45 bg-settings-surface p-3">
        <h3 className="flex items-center gap-2 text-[13px] font-medium text-foreground">
          <FlaskConical className="h-4 w-4 text-primary" aria-hidden />
          {tx("settings.memory.backtest.title", "回测")}
        </h3>
        <p className="mt-1 text-[12px] leading-5 text-muted-foreground">
          {tx(
            "settings.memory.backtest.description",
            "技能改动先在「技能进化」里做基线与候选的配对回测；记忆实验与完整评测报告在设置 → Evaluation。",
          )}
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={onOpenSkills}>
            {tx("settings.memory.backtest.openSkills", "打开技能回测")}
          </Button>
          <Button size="sm" variant="outline" asChild>
            <a href="#/settings?section=eval">
              <ClipboardCheck className="mr-1.5 h-4 w-4" aria-hidden />
              {tx("settings.memory.backtest.openEvaluation", "打开评测中心")}
            </a>
          </Button>
        </div>
      </div>
    </section>
  );
}
