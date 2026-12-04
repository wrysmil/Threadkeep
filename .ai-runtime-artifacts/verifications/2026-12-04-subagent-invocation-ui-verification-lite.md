---
artifact: verification-lite
route: Tier 1 Leader 直做
skills:
  - design-taste-frontend
  - source-driven-development
  - verification-before-completion
source:
  - 用户："子Agent调用的UI优化一下…按你推荐的来：chip 要，运行中展开、结束后自动收起，结果只给一行加「查看完整」，直接实现"
  - 用户："这个就不要了…然后再优化下这个聊天页面的一些动效"
  - 用户："这个不太行，换为转圈"
created_at: 2026-12-04
tier: 1
---

# 子 Agent 调用 UI 优化 — 轻量验证（Tier 1）

## 范围

- 按截图删除右侧「子 Agent 执行详情」：删除 `SubagentExecutionPanel.tsx`；`RightSurface` 只保留 `workbench | tools | file | knowledge`，chip 与工作台跳转统一改为定位并展开主对话里的内联块。
- `SubagentExecutionActivity.tsx`：入口行改为「头部按钮 + 展开开关 + 内联时间线 + 结果一行」；运行中默认展开、终态自动收起、用户手动切换后不再自动收回。**运行态不再显示「运行中」文字，改为主色转圈；读屏仍通过 `aria-label` 与 `sr-only` 获得 Running 状态。**
- 终态副行只显示已完成工具数，不再显示过时的 `lastAction`；结果只取正文首行（跳过 Markdown 标题行），「查看完整」在原处展开全文并可「收起」，不会再打开右侧面板，也不会连带展开工具时间线。
- `SubagentExecutionChip.tsx`（新增）：顶栏「N 个子智能体」计数 + 列表，点击条目定位并强制展开对应内联块；无子 Agent 调用时不渲染。
- `ThreadShell.tsx`：chip 接入 `ThreadHeader.sessionInfoAction`；`handleRevealExecution` 切回对话视图、关闭工具面、定位内联块并滚动到可见区域，不新增 mutation。
- 动效：子 Agent 块、时间线逐行、参数面板、全文展开、结果行、chip 与下拉项使用现有 StyleKit `motion-fade-in-up` / `motion-scale-in` 基元；聊天页新消息、首个流式正文、等待态与活动行补轻量入场；`prefers-reduced-motion` 沿用全局降级。
- `WorkbenchProgress`：终态子 Agent 卡片不再显示过时的“正在整理结果”，只保留名称与状态徽标。
- `i18n/locales/*/common.json`（10 个语言）：新增 `chip` / `chipAria` / `toggle` / `viewFull` / `collapseFull`。
- 图标与 Logo：本机未安装 `oil-icon` 与 `logo-generator-skill`，本轮未替换图标或 Logo；LobeHub / Motion 仅作动效参考，未引入新依赖。
- 路由判定：Tier 1（Leader 直做，多文件 + 跑测试 + 真实网关联调）

## 命令与结果

| 命令 | 结果 |
| --- | --- |
| `npx tsc -p tsconfig.build.json --noEmit` | 通过（无输出） |
| `npx eslint --config eslint.config.js <改动文件> --max-warnings 0` | 通过（无输出） |
| `npx vitest run --config vitest.local.config.ts src/tests/subagent-execution-activity.test.tsx src/tests/right-surface.test.tsx src/tests/thread-shell.test.tsx src/tests/subagent-execution-flow.test.tsx src/tests/session-workbench.test.tsx src/tests/session-workbench-live.test.tsx src/tests/workbench-memories.test.tsx` | 7 files / 126 tests passed |
| `npx vitest run --config vitest.local.config.ts src/tests/subagent-execution-activity.test.tsx src/tests/thread-shell.test.tsx`（转圈版复验） | 2 files / 96 tests passed |
| `node .ai-runtime-artifacts/verifications/2026-12-04-subagent-live-run.cjs` | 新真实会话：入口出现；运行态转圈 `count=1`；约 125 秒后终态 `succeeded`；1 条 404 资源错误，无 pageerror |
| `node .ai-runtime-artifacts/verifications/2026-12-04-subagent-live-inline.cjs` | `entry=1`；查看完整后 `fullResult=1`、`timeline=0`、`oldPanel=0`；收起后 `fullResult=0`；点入口后 `timeline=1`；无 pageerror |

## 浏览器验收

截图目录：`.ai-runtime-artifacts/verifications/subagent-live/`

- `03-running-spinner.png`：真实运行态，标题后只显示主色转圈，不再出现「运行中」文字。
- `12-inline-collapsed.png`：终态自动收起，结果一行 +「查看完整」；右侧仅保留正常工作台，无执行详情面板。
- `13-inline-full-result.png`：点「查看完整」后在原处展开全文，工具时间线保持收起。
- `14-inline-toggle.png`：点入口行展开工具时间线，全文已收起，右侧执行详情仍不存在。

## 真实网关联调（已通过）

环境：网关 `127.0.0.1:8765`（`~/.nanobot/config.json` 的 `channels.websocket.tokenIssueSecret` 走 `bootstrapSecret` 自动登录），WebUI dev `127.0.0.1:5173`（`vite.local.dev.config.ts`），模型 `deepseek/deepseek-v4.1-flash`（provider `custom-command-ai`）。

真实对话：`请使用 spawn 工具派一个子 Agent 去查询纳斯达克综合指数今天的收盘涨幅，等它返回结果后你再用一句话总结。`

| 观察点 | 结果 |
| --- | --- |
| 子 Agent 是否真的派发 | 是。`~/.nanobot/workspace/runtime/agent-executions.db` 记录 `invocationId=39185467-d410-4c78-a111-a078678d4ac7`、`chatId=443a8ed3-e2d4-48f6-9619-9a1654ef44d2`、`status=succeeded`、`durationMs=125735`、`completedToolCount=14`、`lastSeq=71` |
| 运行态是否显示转圈 | 是。`data-testid="subagent-execution-running-spinner"` 命中 1 次（`03-running-spinner.png`） |
| 终态是否自动收起 | 是。终态 `timeline-visible = 0`，结果行显示正文首行 |
| 「查看完整」是否原处展开 | 是。`fullResult=1`，同时 `timeline=0`；不会打开右侧面板（`13-inline-full-result.png`） |
| 手动展开工具时间线 | 是。点入口行后 `timeline=1`，`fullResult=0`（`14-inline-toggle.png`） |
| 右侧执行详情是否移除 | 是。`oldPanel=0`，页面只剩工作台 |
| pageerror | 0 |

截图目录：`.ai-runtime-artifacts/verifications/subagent-live/`（`03-running-spinner.png`、`12-inline-collapsed.png`、`13-inline-full-result.png`、`14-inline-toggle.png`）

脚本：`.ai-runtime-artifacts/verifications/2026-12-04-subagent-live-run.cjs`（发消息、等运行态转圈并等终态）、`2026-12-04-subagent-live-inline.cjs`（复验内联展开/收起与旧面板移除）

## 未验证项

- 真实运行只覆盖了单个子 Agent（`maxConcurrentSubagents=1`）；多子 Agent 并行时 chip 计数与多条内联块的排布未实测。
- 观察服务降级（`connectionStale` / `historyLimited`）在内联块里的表现未实测。
- 长结果全文内联展开在窄屏（`< 860px`）下的滚动与换行未实测。
- chip 与内联块在窄屏下的换行未实测。

## Next

- 任务完成 → 无需暂停（除非用户要求 commit/MR）
- 如需提交：走 `git-xywh` + `harness-kit/project.git.md`
