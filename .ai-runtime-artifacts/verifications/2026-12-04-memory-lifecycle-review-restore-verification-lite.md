---
route: modify
created_at: 2026-12-04
status: done
---

# 记忆生命周期三处修复验证（lite）

## 改了什么

1. `stats.review_due` 口径：`_decay_pass` 把到期判定提到 `is_decay_exempt` 之前。
   豁免类型（preference / rule / importance ≥ 0.9）到期会计入审计，但仍不归档。
2. 已过期记忆可恢复：新增 `decay.restore_archived`，清空 `expires_at`、把
   `decay_archived` 迁到 `decay_restored`，再按 `mark_reviewed` 重排完整周期。
   `mark_reviewed` 同时刷新 `last_accessed_at`（复核 = 一次显式引用）。
3. 术语拆分：空闲链路改称「提取 / 整理」（`write_review._PROMPT`、
   `loop._memory_workspace_scope_for_context`、`schema.memory_review_confirm_writes`），
   「复核」只指到期确认。

## 接线

- 后端：`memory_routes`（`memory-restore` + `restore_memory` 操作）、
  `gateway_services`、`settings_routes._SYSTEM_ROUTES`、
  `settings_routes._MEMORY_MUTATION_PATHS`（顺带补回漏登记的 `memory-review`）、
  `ws_http._WEBUI_MUTATION_PATHS`。
- 前端：`api.restoreMemory` → `memory.restore`；列表过期行与详情弹窗各有「恢复」入口，
  成功后刷新列表并同步关闭详情。

## 验证

| 范围 | 结果 |
| --- | --- |
| `tests/memory/test_decay.py` | 25 passed（新增豁免到期计数、恢复、复核刷新引用时间、幂等） |
| `tests/memory` + 记忆域 WebUI 路由 | 1239 passed |
| `tests/webui` 全量 | 1282 passed / 3 skipped；`test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget` 失败，属既有问题（`nanobot/session/manager.py` 无本地改动） |
| `ruff check`（改动文件） | All checks passed |
| `webui` vitest（memory 相关） | `api-memory` 12 passed；`memory-presentation` 新增用例通过，`显示记忆页标题并保留分类和筛选` 在 HEAD 版本同样失败，属既有问题 |
| `webui` 构建 | 通过（需把 `TEMP`/`TMP` 指到工作区，系统临时目录有权限问题） |

## 真实库干跑

在真实库副本上对 `demo-expired-20261204-01` 执行恢复：

```
BEFORE expires_at = 2025-09-01T00:00:00+00:00
AFTER  expires_at = None
AFTER  review_after = 2027-06-02T16:45:00+00:00
AFTER  last_reviewed_at / last_accessed_at = 2026-12-04T16:45:00+00:00
second call (idempotent) = True
```

## 待办

- Gateway（pid 74536）仍是旧进程，需重启后才能从页面点到 `memory.restore`。
- 4 条 `demo-*` 演示记忆仍在真实库，实测后可询问是否清理。

## 真实页面复测（已完成）

- 已重启 Gateway（新监听进程 PID 89608）。
- 在「长期信息 → 内容 → 全局记忆」筛选演示数据，点击第一条「恢复」后，
  页面立即移除该行的「已过期 / 恢复」状态；记录重新显示为有效记忆。
- 控制台 error / warn：0 条。
- 按授权清理 4 条演示记录：`demo-due-20261204-01`、
  `demo-expired-20261204-01`、`demo-expired-20261204-02`、
  `demo-expired-20261204-03`；删除后页面搜索「演示」显示 0 条。
