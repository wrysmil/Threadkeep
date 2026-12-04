---
artifact: implementation-dispatch
route: orchestration:dispatcher-workflow
plan: .ai-runtime-artifacts/plans/2026-12-04-memory-write-receipt-plan.md
skills:
  - writing-plans
  - orchestration
skills_evidence:
  - harness-kit/.agents/skills/writing-plans/SKILL.md
  - harness-kit/core/orchestration/dispatcher-workflow.md
source:
  - harness-kit/core/orchestration/dispatcher-workflow.md
  - .ai-runtime-artifacts/plans/2026-12-04-memory-write-receipt-plan.md
created_at: 2026-12-04
---

# 记忆写入回执 — Harness 执行图

> 实施步骤以 **plan** 为准；本文件只描述并行 GROUP / WU 与派发。多轮审阅时优先改本文件，避免扰动 plan 内 Task 细步。

## 前置

- **WORKTREE-INIT**：`D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt`，基线取当前 `desktop-app-v2` 的 HEAD。
- 当前工作区有未提交改动（`docs/memory-refactor/README.md`、`memory/state.db`、一份 review 产物），均**不涉及**本计划要改的 `nanobot/` 与 `webui/src/` 文件；建 worktree 时以 HEAD 为基线即可。
- 并发上限 4（含 Leader），同一 GROUP 内并行数不超过 3。

## 执行图

```markdown
GROUP-1:
  WU-01: 回执契约 | 标题: ToolResult 承载 receipt 并随 tool_events 透传 | 文件: nanobot/agent/tools/base.py, nanobot/utils/progress_events.py, tests/utils/test_progress_events_receipt.py | 依赖: 无 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto

GROUP-2:
  WU-02: 运行时记忆回执 | 标题: runtime_memory 写入附带回执 | 文件: nanobot/agent/tools/runtime_memory.py, tests/memory/test_runtime_memory_tool.py | 依赖: WU-01 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto
  WU-03: 语义记忆回执 | 标题: add_memory / memory_space_remember / memory_delete / memory_space_forget 回执 | 文件: nanobot/agent/tools/memory_admin.py, tests/agent/test_semantic_memory_tools.py | 依赖: WU-01 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto
  WU-04: 项目文档回执 | 标题: document_create / document_manage 回执 | 文件: nanobot/agent/tools/project_documents.py, tests/agent/tools/test_project_documents.py | 依赖: WU-01 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto

GROUP-3:
  WU-05: 工作台读取运行时记忆 | 标题: 新增会话作用域只读投影并合入工作台快照 | 文件: nanobot/webui/memory_api.py, nanobot/webui/memory_routes.py, nanobot/webui/gateway_services.py, nanobot/webui/session_workbench.py, tests/webui/test_session_workbench.py | 依赖: 无 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto

GROUP-4:
  WU-06: 前端回执聚合 | 标题: receipt 类型与 buildMemoryReceipts 降级解析 | 文件: webui/src/lib/types.ts, webui/src/lib/memory-receipts.ts, webui/src/tests/memory-receipts.test.ts | 依赖: WU-01 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto
  WU-07: 回执条与挂载 | 标题: MemoryReceiptBar 组件并挂到回合活动区块 | 文件: webui/src/components/thread/MemoryReceiptBar.tsx, webui/src/components/thread/ThreadMessages.tsx, webui/src/tests/memory-receipt-bar.test.tsx | 依赖: WU-06 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto
  WU-08: 写工具文案 | 标题: 记忆写工具归入 memory-write 家族并补中文文案 | 文件: webui/src/components/thread/activity/generic-tool-model.ts, webui/src/tests/generic-tool-model.test.ts | 依赖: 无 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto
  WU-09: 工作台展示 | 标题: 运行时记忆卡片、重要度与分支范围 | 文件: webui/src/components/workbench/session-workbench-api.ts, webui/src/components/workbench/workbench-context.tsx, webui/src/tests/workbench-memories.test.tsx | 依赖: WU-05 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt | branch: harness/wt-2026-12-04-memory-write-receipt | wu_skills: auto

GROUP-5:
  WU-10: 全量验证 | 标题: 后端与前端测试、构建、lint、类型检查与验证产物 | 文件: .ai-runtime-artifacts/verifications/2026-12-04-memory-write-receipt-verification-lite.md | 依赖: WU-02, WU-03, WU-04, WU-05, WU-07, WU-08, WU-09 | wu_type: chore | agent_role: test-engineer | workspace_scope: none | worktree_path: n/a | branch: n/a | wu_skills: auto
```

## 派发顺序与并发

1. 先派 **WU-01**（契约），其余后端与前端 WU 都以它的字段名为准。
2. WU-01 完成后同时可跑：WU-02、WU-03、WU-04、WU-05、WU-06、WU-08（各自文件不重叠）。
3. WU-06 完成后跑 WU-07；WU-05 完成后跑 WU-09。
4. 全部完成后由 Leader 跑 WU-10，并按 `harness-kit/core/orchestration/dispatcher-workflow.md` 做尾盘。

## 跨 WU 契约

| 字段 | 取值 | 约束方 |
| --- | --- | --- |
| `receipt.layer` | `runtime` / `semantic` / `document` | WU-01 定义，WU-02~04、WU-06 遵守 |
| `receipt.status` | `written` / `unchanged` / `skipped` / `failed` | 同上 |
| `receipt.summary` | 截断到 120 字 | 后端生成，前端只展示 |
| `memories[].source` | `runtime_memory:user` / `runtime_memory:memory` | WU-05 产出，WU-09 消费 |

## 变更记录（可选）

| 轮次 | 日期 | 变更摘要 |
| --- | --- | --- |
| 1 | 2026-12-04 | 初稿 |

## Next

- 执行图确认 → 说「开始实现」或「并行执行」
- 只改 plan 任务、不改并行策略 → 仅改 `*-plan.md`
- 只改 WU 拆分 / 依赖 → 改本文件并告知 Leader 审阅
