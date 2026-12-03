---
artifact: collective-test
route: orchestration:collective-closeout
plan: .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-plan.md
skills:
  - verification-before-completion
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
source:
  - .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-plan.md
  - .ai-runtime-artifacts/execution-logs/2026-12-02-runtime-memory-execution-log.md
created_at: 2026-12-02
---

# 阶段 1「运行时记忆」集体测试

分支 `desktop-app-v2`，基线 `3c897359`。所有命令在本机 venv / `webui/node_modules/.bin` 下实际执行。

## 命令与结果

| # | 命令 | 结果 |
| --- | --- | --- |
| 1 | `.venv/bin/python -m pytest tests/memory -q` | **1072 passed**, 10 warnings, 7.88s（含端到端注入 2 例） |
| 2 | `.venv/bin/python -m pytest tests/agent/tools -q` | **176 passed**（子 Agent 执行） |
| 3 | `.venv/bin/python -m pytest tests/webui -q` | 1249 passed, 2 skipped, **1 failed**（预存在，见下） |
| 4 | `webui/node_modules/.bin/vitest run src/tests/runtime-memory-view.test.tsx` | **4 passed** |
| 5 | `webui/node_modules/.bin/tsc -p tsconfig.build.json` | 退出码 0，无输出 |
| 6 | `webui/node_modules/.bin/vite build` | `✓ built in 6.61s`（仅既有 chunk 体积告警） |
| 7 | `.venv/bin/ruff check <本次改动文件与新测试>` | `All checks passed!` |
| 8 | `.venv/bin/basedpyright nanobot/memory/runtime.py` | `0 errors, 0 warnings, 0 notes` |

## 预存在失败（与本阶段无关）

`tests/webui/test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget` 断言 `'' == 'visible preview'`。子 Agent 用 `git archive HEAD` 导出干净副本复跑同样失败，确认非本次改动引入；涉及 `session_list_index` 的 preview 跳过逻辑，建议单独立项。

## 本阶段发现的实现缺陷（已修）

**工具执行契约**：`RuntimeMemoryTool.execute` 最初写成同步 `def`，而基类与调用链（`ToolRegistry.execute`、`tools/execution.py`、`loop.py`）都是 `await tool.execute(...)`。直接调用工具的单元测试发现不了，实际链路会抛 `TypeError: object ToolResult can't be used in 'await' expression` 并被吞成工具错误。已改为 `async def`，并补 `test_tool_is_awaitable_through_registry`：经 `ToolRegistry.register` + `await registry.execute(...)` 真实调用，锁住该契约。

## 验收标准对照

| # | 验收项 | 证据 |
| --- | --- | --- |
| 1 | 旧库可升级 | `test_init_schema_is_idempotent_and_keeps_existing_rows` + 命令 1 全绿 |
| 2 | 表结构完整 | `test_runtime_memory_table_exists` 断言列集合 |
| 3 | 精确去重 | 服务与 API 两处用例断言 `Entry already exists (no duplicate added).` 且条目数不变 |
| 4 | 空白规范化 | `test_whitespace_collapse_makes_two_spellings_identical`、`test_punctuation_difference_is_a_separate_entry` |
| 5 | 唯一匹配 | `test_replace_requires_unique_match`、`test_remove_requires_existing_entry` |
| 6 | 容量 | `test_capacity_is_enforced_before_writing`（4 KiB / 10 KiB） |
| 7 | 作用域 | `test_section_respects_workspace_isolation` + `test_user_entry_written_from_project_is_global` |
| 8 | 分支 | `test_branch_scope_filters_projection`、`test_section_hides_branch_scoped_rules_elsewhere` |
| 9 | Agent 工具 | 8 个工具用例 + 注册表契约用例；关闭总开关时 `enabled(ctx) is False` |
| 10 | 回合注入 | `test_runtime_memory_injection.py` 4 用例（纯渲染）+ `test_runtime_memory_loop_injection.py` 2 用例（真实 `AgentLoop._dispatch` → system prompt，覆盖开/关总开关两条路径） |
| 11 | 管理页 | `runtime-memory-view.test.tsx` 4 用例 + `tsc`/`vite build` 通过 |
| 11b | 路由登记 | `test_route_table_registers_runtime_memory_actions`（`_SYSTEM_ROUTES` 与 `_MEMORY_MUTATION_PATHS`） |
| 12 | 静态检查 | 命令 7、8 |
| 13 | 前端构建 | 命令 5、6 |
