---
artifact: execution-log
route: orchestration:dispatcher-workflow
plan: .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-plan.md
skills:
  - writing-plans
  - orchestration
skills_evidence:
  - ~/.agents/skills/writing-plans/SKILL.md
source:
  - .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-plan.md
  - .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-dispatch.md
created_at: 2026-12-02
status: in-progress
---

# 阶段 1「运行时记忆」执行日志

分支 `desktop-app-v2`，基线 `3c897359`。按 dispatch 的 WU-01 → WU-07 串行推进；WU-07（前端）与静态检查以子 Agent 并行执行。

## WU 进度

| WU | 内容 | 状态 | 证据 |
| --- | --- | --- | --- |
| WU-01 | 数据模型与表结构 | 完成 | `tests/memory/test_runtime_memory_schema.py` 4 passed；`_SCHEMA_VERSION` 升 `"4"` |
| WU-02 | 仓储层 CRUD | 完成 | `test_runtime_memory_repository.py` 5 passed |
| WU-03 | 领域服务 | 完成 | `test_runtime_memory_service.py` 14 passed（含画像全局作用域、容量、分支投影） |
| WU-04 | Agent 工具 | 完成 | `test_runtime_memory_tool.py` 8 passed |
| WU-05 | 回合注入 | 完成 | `test_runtime_memory_injection.py` 4 passed；`loop.py` BUILD 阶段拼接 |
| WU-06 | 管理 API 与路由 | 完成 | `test_runtime_memory_api.py` 6 passed（含路由登记守卫） |
| WU-07 | 管理界面 | 完成 | `runtime-memory-view.test.tsx` 4 passed；`tsc` 退出码 0；`vite build` ✓ 6.61s（子 Agent `webui-view`） |

## 回归证据

- `.venv/bin/python -m pytest tests/memory -q` → **1069 passed**（含新增 37 个运行时记忆用例）。
- 两处旧测试把 `_schema_meta.version` 硬编码为 `"3"`（`test_database.py`、`test_vector_sync_state.py`），已改为与 `_SCHEMA_VERSION` 常量比较，避免下次升版再次误报。

## 实施中的偏差与决策

1. **`tool_parameters` 必须装饰类**：首次误写在 `__init__` 上，触发 `TypeError: Can't instantiate abstract class ... 'parameters'`；改为类装饰器后通过。
2. **画像作用域**：`target=user` 在服务层强制归一为 `workspace_id="default"`，否则从项目会话写入的画像在全局投影中永远读不到。
3. **分支探测缓存**：`git rev-parse` 每轮注入都会调用，加 30 秒缓存避免每轮起子进程。
4. **路由登记**：读走认证 GET、写走 WS mutation；`_SYSTEM_ROUTES` 与 `_MEMORY_MUTATION_PATHS` 缺一即 404，已用 `test_route_table_registers_runtime_memory_actions` 守住。
5. **并发执行**：WU-07 交子 Agent（前端）实施，同时派子 Agent 做 `ruff`/`basedpyright`/回归检查；两者文件范围不重叠（`webui/` 与 `nanobot/`）。

## 静态检查（子 Agent `backend-lint`）

- `ruff`：本次改动文件 **All checks passed**；修掉 3 项本次引入问题（`loop.py` 缺 `MemoryDatabase` TYPE_CHECKING 导入、`memory_api.py` 未用导入与排序）。剩余 28 条均在历史文件、非本次 diff。
- `basedpyright`：`runtime.py` 0 错误；其余报错行全部落在本次 diff 之外。修掉 1 项真实缺陷：工具 `execute` 由同步改 `async`（见下）。
- 回归：`tests/memory` 1069 passed、`tests/agent/tools` 176 passed、`tests/webui` 1249 passed / 2 skipped / 1 failed（预存在，已用干净副本复现）。

## 新增回归守卫

- `test_tool_is_awaitable_through_registry`：经 `ToolRegistry` 真实调用，防止 `execute` 契约再次退回同步实现。
- `tests/memory/test_runtime_memory_loop_injection.py`：端到端验证「写库 → system prompt 出现运行时记忆段」（子 Agent `injection-test` 执行）。

## 结论

阶段 1 的 13 条验收标准逐条取证完成，明细见 [集体测试](../verifications/2026-12-02-runtime-memory-collective-test.md)。
