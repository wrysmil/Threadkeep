---
artifact: verification-lite
route: orchestration:dispatcher-workflow -> batch-closeout
skills:
  - verification-before-completion
skills_evidence:
  - harness-kit/artifact-templates/verification-lite.md
source:
  - .ai-runtime-artifacts/plans/2026-12-04-memory-write-receipt-plan.md
created_at: 2026-12-04
tier: 3
---

# 记忆写入回执 — 全量验证（WU-10）

## 范围

- 后端：`nanobot/agent/tools/{base,memory_admin,project_documents,runtime_memory}.py`、`nanobot/utils/progress_events.py`、`nanobot/webui/{gateway_services,memory_api,memory_routes,session_workbench}.py`
- 前端：`webui/src/lib/memory-receipts.ts`、`webui/src/components/{thread/MemoryReceiptBar,thread/ThreadMessages,workbench/session-workbench-api,workbench/workbench-context,generic-tool-model}.tsx` 及对应测试
- 路由判定：Tier 3（多 WU 并行编排，批次收尾）

## 环境

- worktree：`D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt`
- 分支：`harness/wt-2026-12-04-memory-write-receipt`，基线 `4be0b1c8`
- Python：主仓库 venv，`PYTHONPATH` 指向 worktree
- 前端缓存隔离：`bunx vitest run --config vitest.local.config.ts`

## 命令与结果

| 命令 | 结果 |
| --- | --- |
| `pytest`（回执、运行时记忆、语义记忆、项目文档、工作台、工具执行，共 12 个文件） | **116 passed** |
| `bunx vitest run --config vitest.local.config.ts`（全量） | 2230 项：2224 passed / 4 failed（2 个文件为基线既有失败，另 2 个为并行争用，单跑通过） |
| `bunx vitest run --config vitest.local.config.ts`（回执、工作台、活动文案 6 个测试文件） | **6 files / 115 tests passed** |
| `bun run build`（`TMP/TEMP` 指向工作副本内 `.tmp`） | 构建成功 14.58s，`✓ built` |
| `bunx tsc -p tsconfig.build.json --noEmit` | exit 0 |
| `ruff check --no-cache`（仅本次改动的 14 个 Python 文件） | All checks passed |
| `uv run --no-sync basedpyright`（仅本次改动文件，与基线同文件对比） | 无新增错误：`project_documents.py` 0→0，`session_workbench.py` 0→0，`execution.py` 0→0，`runtime.py` 0→0，`runtime_memory.py` 仅剩基线 2 条 `name/description` override |

## 基线既有失败（非本次引入）

| 文件 | 用例 | 说明 |
| --- | --- | --- |
| `webui/src/tests/i18n.test.tsx` | keeps every locale aligned with the English resource shape | `zh-TW` 缺 `settings.memory.projectDocuments.{savedRefreshFailed,deletedRefreshFailed,copyFailed}`，在主仓库基线同样失败 |
| `webui/src/tests/memory-presentation.test.tsx` | 显示记忆页标题并保留分类和筛选 | 找不到「搜索语义记忆」标签，主仓库基线同样失败 |

## 并行争用说明

全量 vitest 中 `project-documents-view`、`settings-providers` 两个文件失败；单独复跑 15 项全部通过，属多进程争用测试 DOM/时序，非代码缺陷。首轮还出现过 `knowledge-page`、`preview-thread` 同类误报。

## 审查整改（review → fix）

| 来源 | 问题 | 处理 |
| --- | --- | --- |
| code-reviewer P1 | 重复 add / 同内容 replace 仍计 `written` | `runtime.py` 增加 `unchanged` 标记，工具映射为 `unchanged`；新增 2 条测试 |
| code-reviewer P1 | 失败回执在 `execute_tool_calls` 被转成 `str` 丢失 | `_with_retry_hint` 保留 `ToolResult` 与 `receipt`；新增真实执行链路测试 |
| code-reviewer P2 | 项目文档搜索也挂 `document/written` 回执 | 仅 `create/update/archive` 挂回执；搜索测试断言 `receipt is None` |
| code-reviewer P2 | 旧文案 `suppressed` 被判失败、未知结果被丢弃 | `suppressed` → `skipped`；新增 `unknown` 状态仅展示不计数；补英文旧文案规则 |
| code-reviewer P2 | 工作台运行时记忆静默截断 | payload 增加 `counts`，快照增加 `runtime_memory_truncated`，前端提示「另有 N 条」 |
| code-reviewer / perf P2 | 删除显示成「写入记忆」、计数口径混乱 | 回执按 action 显示新增/更新/删除/归档/遗忘；头部改为「变更 N + 未变更 N + 失败 N」 |
| perf P1 | 回执按活动段统计、删除算写入 | 按 `turnId` 聚合并挂到回合最后一个显示单元；新增跨 activity segment 测试 |
| perf P2 | 重要度显示原始枚举、长分支不折叠 | `critical/normal/low` → 关键/普通/低（Critical/Normal/Low）；分支超过 2 个显示 `+N` 并保留 title |
| security P2 | 每次轮询都执行 `git rev-parse` | 增加 30 秒 TTL 缓存并补测试；分支失败仍按规格视为「无分支限制」 |

### 未处理的 P2（记录为后续加固）

- 回执 summary 会带记忆正文，并随 toolEvents 持久化；这是当前规格的摘要设计，若需脱敏应改为只传 ID/长度。
- 工作台 runtime 投影使用宽泛 `except Exception`，未来权限异常会被降级为「不可用」；建议改为区分 `PermissionError`。

## 环境注意

- 工作树在系统 Temp 下 esbuild 临时文件被拒绝删除；将 `TMP/TEMP` 指向工作副本内目录后可正常构建。主仓库同环境构建亦成功，排除代码问题。

## 实机验收（2026-12-04 11:40 补充，已合并到 desktop-app-v2 `356ea48f`）

真实 gateway（`python -m nanobot gateway`，监听 8765）+ Vite dev（5173）端到端点击验收通过。

| 验收点 | 证据 |
| --- | --- |
| 回合底部「本回合记忆 · 变更 1」，展开后显示「运行时记忆 · 更新 · <正文>」 | `verifications/ui-shots/receipt-expanded.png` |
| 工作台「记忆」页签同时展示长期记忆与「工作记忆 / 用户画像 / 普通 / 已持久化」卡片 | `verifications/ui-shots/workbench-memory.png` |

用户最初「底部没有回执」的两个真实原因：

1. 截图中的会话是 11-05 旧回合，走文件写记忆，没有 `runtime_memory` 工具事件，因此不会有回执；
2. 本地 gateway 进程启动于 12-03 11:52，早于 12-04 11:10 的合并提交，跑的是旧代码。

重启 gateway 后新回合产生结构化回执（旧网关回合只有前端文本降级回执，可作为对照）。

截图用的临时数据（1 条 `runtime_memory` 记录 `shot-*`）已删除，库内 `runtime_memory` 回到 0 条；工作台刷新后卡片消失。合并后回归：后端 `129 passed`，前端 `115 passed`。

## 未验证项

- 回执持久化（刷新页面后仍在）由后端投影与前端解析测试覆盖，未单独做刷新后的浏览器截图。
- 工作台 `critical` 琥珀色在明暗主题下的对比度未做真实浏览器截图测量（组件级断言已覆盖）。

## 结论

PASS（附带 2 个基线既有失败，未由本次改动引入）。
