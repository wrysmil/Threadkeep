---
artifact: verification-lite
route: Tier 1 Leader 直做
skills:
  - source-driven-development
  - verification-before-completion
source:
  - 用户："然后现在发送信息没有哪个follow up ，steer那种吗，"
created_at: 2026-12-04
tier: 1
---

# 输入框 Follow-up / Steer 入口 — 轻量验证（Tier 1）

## 范围

- 运行中占位文案从「模型正在回复…」改为可操作提示：「输入跟进消息：Enter 排队 · 再按 Enter 立即引导」。
- 运行中已有草稿时，在停止按钮左侧显示「立即引导」按钮；点击后以 `continueActiveTurn: true` 注入当前回合，不清空此前已经排队的引导消息。
- 排队行操作从「引导」改为「立即引导」，保留编辑、删除、拖动排序。
- 排队引导列表从输入框卡片内部移到输入框上方，使用与输入框同宽的独立悬浮卡片，避免把输入框的焦点边框和排队内容混在一起。
- 10 个 locale 同步新增 `placeholderStreamingGuidance` / `guidanceNow`，并更新 `queued.guide`。
- 不修改后端协议，不新增依赖；沿用现有 WebSocket steering 路径。

## 命令与结果

| 命令 | 结果 |
| --- | --- |
| `npx tsc -p tsconfig.build.json --noEmit` | 通过（无输出） |
| `npx eslint --config eslint.config.js src/components/thread/ThreadComposer.tsx src/tests/thread-composer.test.tsx --max-warnings 0` | 通过（无输出） |
| `npx vitest run --config vitest.local.config.ts src/tests/thread-composer.test.tsx` | 1 file / 103 tests passed |

## 真实联调（已通过）

环境：网关 `127.0.0.1:8765`、WebUI dev `127.0.0.1:5173`、模型 `deepseek/deepseek-v4.1-flash`。

真实对话：让 Agent 执行一个 30 秒的 Python 等待命令，在运行中先后注入两条跟进消息。

| 观察点 | 结果 |
| --- | --- |
| 运行中提示 | placeholder 为「输入跟进消息：Enter 排队 · 再按 Enter 立即引导」，停止按钮同时存在 |
| 第一次 Enter | 生成 1 条「排队中的引导消息」，正文未发送；DOM 检查 `insideComposer=false`、`aboveComposer=true` |
| 第二次 Enter | 排队行消失，跟进消息进入当前回合，回合仍在运行 |
| 草稿态「立即引导」 | 按钮出现 1 次，可访问名称为「立即引导」 |
| 点击「立即引导」 | 第二条跟进消息进入当前回合，按钮消失，回合仍在运行 |
| 回合结束 | placeholder 恢复「输入消息…」，停止按钮消失，两条跟进消息都保留在会话中 |
| pageerror | 0；仅有 1 条无路径的静态资源 404 控制台记录 |

截图目录：`.ai-runtime-artifacts/verifications/composer-steer-live/`

- `01-queued.png`：运行中输入并按 Enter 后，独立的排队卡片位于输入框上方，行内显示「立即引导」。
- `02-steered-by-enter.png`：第二次 Enter 后排队行消失，当前回合继续。
- `03-steer-button-visible.png`：草稿态「立即引导」按钮显示在停止按钮左侧。
- `04-steered-by-button.png`：点击按钮后草稿清空，当前回合继续。
- `05-completed.png`：真实回合结束后的会话结果。

脚本与原始日志：

- `.ai-runtime-artifacts/verifications/2026-12-04-composer-steer-live.cjs`
- `.ai-runtime-artifacts/verifications/composer-steer-live/report.json`

## 未验证项

- 窄屏（< 860px）下新增按钮与模型徽标的挤压表现未单独截图。
- 多客户端同时对同一回合发送引导时的所有权仲裁仍依赖既有后端逻辑，本轮未做多客户端联调。

## Next

- 任务完成；如需提交，走 `git-xywh` + `harness-kit/project.git.md`。
