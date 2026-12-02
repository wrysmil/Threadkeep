---
artifact: implementation-dispatch
route: orchestration:dispatcher-workflow
plan: .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-plan.md
skills:
  - writing-plans
  - orchestration
skills_evidence:
  - ~/.agents/skills/writing-plans/SKILL.md
source:
  - harness-kit/core/orchestration/dispatcher-workflow.md
  - .ai-runtime-artifacts/specs/2026-12-02-runtime-memory-spec.md
created_at: 2026-12-02
---

# 第一阶段：运行时记忆 — Harness 执行图

> 实施步骤以 **plan** 为准；本文件只描述 GROUP / WU 与依赖。全部 WU 严格串行，后一个依赖前一个的产物，因此不存在可并行扇出。

## 执行图

```markdown
GROUP-1 存储基座（串行）
  WU-01: Task 1 数据模型与表结构 | 标题: 新增运行时记忆表 | 文件: nanobot/memory/models.py, nanobot/memory/database.py, tests/memory/test_runtime_memory_schema.py | 依赖: 无 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: n/a | branch: desktop-app-v2 | wu_skills: auto
  WU-02: Task 2 仓储层读写 | 标题: 运行时记忆 CRUD | 文件: nanobot/memory/repository.py, tests/memory/test_runtime_memory_repository.py | 依赖: WU-01 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: n/a | branch: desktop-app-v2 | wu_skills: auto
  WU-03: Task 3 领域服务 | 标题: 规范化与容量语义 | 文件: nanobot/memory/runtime.py, tests/memory/test_runtime_memory_service.py | 依赖: WU-02 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: n/a | branch: desktop-app-v2 | wu_skills: auto

GROUP-2 接入 Agent（串行）
  WU-04: Task 4 Agent 工具 | 标题: runtime_memory 工具 | 文件: nanobot/agent/tools/runtime_memory.py, nanobot/agent/loop.py, tests/memory/test_runtime_memory_tool.py | 依赖: WU-03 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: n/a | branch: desktop-app-v2 | wu_skills: auto
  WU-05: Task 5 回合注入 | 标题: 每轮注入运行时记忆 | 文件: nanobot/memory/runtime.py, nanobot/agent/loop.py, tests/memory/test_runtime_memory_injection.py | 依赖: WU-04 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: n/a | branch: desktop-app-v2 | wu_skills: auto

GROUP-3 管理界面（串行）
  WU-06: Task 6 管理 API 与路由 | 标题: 运行时记忆管理接口 | 文件: nanobot/webui/memory_api.py, memory_routes.py, gateway_services.py, settings_routes.py, tests/memory/test_runtime_memory_api.py | 依赖: WU-05 | wu_type: feature | agent_role: coder | workspace_scope: wu | worktree_path: n/a | branch: desktop-app-v2 | wu_skills: auto
  WU-07: Task 7 管理界面 | 标题: 运行时记忆页 | 文件: webui/src/lib/api.ts, webui/src/components/settings/memory/RuntimeMemoryView.tsx, MemorySection.tsx, webui/src/tests/runtime-memory-view.test.tsx | 依赖: WU-06 | wu_type: ui | agent_role: coder | workspace_scope: wu | worktree_path: n/a | branch: desktop-app-v2 | wu_skills: auto
```

## 尾盘验收

七个 WU 完成后按 plan 的「验收标准」逐条取证，再落盘 `verifications/*-collective-test.md` 与 `reviews/*-code-review.md`。

## Next

- 执行图确认 → 说「开始实现」（串行逐 WU）或「并行执行」（本图无可并行项，仍建议串行）
- 只改 plan 任务细步、不改 WU 拆分 → 仅改 `*-plan.md`
- 只改 WU 拆分 / 依赖 → 改本文件并告知 Leader 审阅
