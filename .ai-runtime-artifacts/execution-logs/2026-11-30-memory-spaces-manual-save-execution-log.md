---
artifact: execution-log
route: orchestration:dispatcher-workflow
skills:
  - orchestration
  - test-driven-development
  - verification-before-completion
source:
  - .ai-runtime-artifacts/specs/2026-11-30-memory-evolution-and-spaces-spec.md
  - .ai-runtime-artifacts/plans/2026-11-30-memory-spaces-manual-save-plan.md
created_at: 2026-11-30
worktree:
  id: local
  path: /Users/mima0000/Documents/学习-001/rea-项目/Zhixu
  branch: feature/desktop-app
  base_ref: 3c89735
  head_ref: 未提交（工作区改动）
---

# 记忆空间容器与手动保存 Execution Log

## 实际路由

实现路由（Tier 2，多 task 编码）。按 plan 的 Task 1–5 由 Leader 直接编码，未派子 Agent；每步先落测试再实现，实现后跑测试。

## 变更文件

后端：

- `nanobot/memory/models.py` — `Memory.space_id`；新增 `MemorySpace` 数据类。
- `nanobot/memory/database.py` — schema 升到 v4；新增 `space_id` 列、`memory_spaces` 表与索引；旧库 `ALTER TABLE` 迁移。
- `nanobot/memory/repository.py` — 记忆读写带 `space_id`；空间 CRUD、默认空间幂等创建与旧行回填、按空间计数、移动记忆。
- `nanobot/webui/memory_api.py` — payload 带 `space_id`；列表/搜索/创建支持 `space` 过滤；空间列表、创建、更新接口；`_resolve_space_id` 校验启用与工作区归属，并按空间推断记忆工作区。
- `nanobot/webui/memory_routes.py` — 新增 `memory-spaces`/`memory-space-create`/`memory-space-update` 三个动作与参数校验。
- `nanobot/webui/settings_routes.py`、`nanobot/webui/gateway_services.py`、`nanobot/webui/ws_http.py` — 路径表、真实接线、写动作映射。
- `tests/memory/test_memory_spaces.py`（新增）、`tests/webui/test_memory_spaces_api.py`（新增）、`tests/memory/test_database.py`、`tests/memory/test_vector_sync_state.py` — 空间行为测试与 schema 版本断言。

前端：

- `webui/src/lib/types.ts`、`webui/src/lib/api.ts` — 空间类型与三个客户端方法，记忆列表/创建透传 `space`。
- `webui/src/components/settings/memory/MemorySpacesPanel.tsx`（新增）— 空间列表、计数、新建、重命名、停用/启用。
- `webui/src/components/settings/memory/MemorySection.tsx` — 页签首位加「记忆空间」，默认页签不变。
- `webui/src/components/settings/memory/MemoryListView.tsx` — 列表增加空间筛选。
- `webui/src/components/thread/SaveMemoryDialog.tsx`（新增）、`webui/src/components/MessageBubble.tsx` — 助手消息底部 Brain 按钮与「保存为记忆」对话框（可编辑内容、选空间、回执/错误）。
- `webui/src/tests/memory-spaces.test.tsx`、`webui/src/tests/save-memory-dialog.test.tsx`（新增）。

## 执行摘要

完成 spec 增量 1：记忆空间作为工作区内逻辑容器落地到模型、SQLite、仓库、WebUI 读写接口与路由；前端记忆中心新增空间页签与列表筛选，助手消息新增「保存为记忆」入口。溢流转存、项目档案、自进化复盘与配对回测未在本批次实现，按 spec 拆后续计划。

## 尾盘门禁

| 门禁 | 产物 | 结论 |
| --- | --- | --- |
| 集体测试 | 见「测试摘要」（未单独落 collective-test 文件） | PASS（除既有失败） |
| 集体审查 | 未执行 | SKIPPED（用户只要求实现，未要求审查） |

## 测试摘要

- `uv run --no-sync pytest tests/memory tests/webui/test_memory_routes.py tests/webui/test_memory_spaces_api.py -q` → **1055 passed**。
- `uv run --no-sync pytest tests/webui -q` → **1255 passed, 2 skipped, 1 failed**；失败为 `tests/webui/test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget`（`assert '' == 'visible preview'`），在 HEAD 基线用 `git stash push -u` 复现，与本改动无关。
- 前端：`node node_modules/vitest/vitest.mjs run` → **2173 passed / 5 failed**；失败为 `knowledge-experience.test.tsx`（4 条 outside dismissal）与 `thread-composer.test.tsx`（context meter），HEAD 基线同样失败。
- 定向回归：`message-bubble.test.tsx`+`message-feedback.test.tsx` 49 passed；`memory-presentation.test.tsx`+`memory-spaces.test.tsx`+`save-memory-dialog.test.tsx` 18 passed。
- 类型检查：`node node_modules/typescript/bin/tsc -p tsconfig.build.json --noEmit` 仅剩既有 `remark-tex-math.ts` 缺依赖报错。
- Lint：`ruff check` 本次改动文件无新增告警；仅 `nanobot/memory/__init__.py` 3 条既有 F401。

## 审查摘要

未执行代码审查。改动已通过类型检查、单元测试与既有回归对照。

## 待验证

- 真实网关下「保存为记忆」端到端（前端 WS 写动作 → 网关 → SQLite → Markdown 投影刷新）。
- 空间停用后召回是否如说明所述停止（`_resolve_space_id` 已拦写入，召回路径未改）。
- `webui/pnpm-lock.yaml` 为本次 `pnpm install` 新生成，仓库原本无 lockfile，是否纳入版本库待定。

## Next

- 尾盘未做 → 如需审查，执行集体审查并落 `reviews/`。
- 下一增量 → 写热记忆溢流转存计划（spec §4）。
- 尾盘通过 → 说「完成」或进入 Git（`git-xywh`）。

---

# 增量 1b：超容转存、联合召回与菜单收编 Execution Log

## 实际路由

实现路由（Tier 2）。承接同一份 spec §4/§5/§7.1，由 Leader 直接编码，TDD：先写失败测试再实现。

## 变更文件

后端：

- `nanobot/memory/space_transfer.py`（新增）— `transfer_hot_overflow(services, *, target_space_id=None)`：校验目标空间（存在、同工作区、启用）、缺省落到默认空间；取热且未固定的条目，按投影预算裁出溢出部分，逐条写 `metadata["hot_member"]=False`、`provenance.generation_method="hot_overflow"`、`space_id`、`index_state="pending"`，提交后刷新 `MEMORY.md` 并返回逐条 `OverflowReceipt`。
- `nanobot/memory/lifecycle.py` — `select_core_facts` 跳过 `hot_member is False` 的条目；抽出 `fit_hot_facts(facts, note_text, *, needs_review)` 返回 `(kept, dropped)`：先按类型取 `TOP_K_PER_SECTION`，再按 `MEMORY_MD_MAX_CHARS` 循环 `_drop_index`；`_render_export` 改为复用它。
- `nanobot/memory/repository.py` — `update_memory` 支持 `space_id`。
- `nanobot/memory/retrieval/engine.py` — 新增 `_visible_space_ids` / `_filter_space_visibility`：停用空间不再进入召回；`retrieve`/`retrieve_with_ids`/`search_hits` 增加 `space_ids` 限定（工作区根上的旧条目不受限）；时间浏览同样过滤。
- `nanobot/webui/memory_api.py` — `transfer_overflow_payload`（`ValueError` → 404 的 `WebUIMemoryError`）。
- `nanobot/webui/memory_routes.py` — 新动作 `memory-space-transfer-overflow`，可选 `space` 参数。
- `nanobot/webui/settings_routes.py`、`nanobot/webui/gateway_services.py`、`nanobot/webui/ws_http.py` — 路径 `/api/settings/memory/spaces/transfer-overflow`、写路径白名单、真实接线、WS 动作 `memory.space.transferOverflow`。
- 测试：`tests/memory/test_hot_overflow.py`（6）、`tests/memory/test_retrieval_spaces.py`（5）、`tests/webui/test_memory_spaces_api.py`（+6）、`tests/webui/test_memory_overflow_route.py`（2，新增）。

前端：

- `webui/src/lib/types.ts` / `api.ts` — `MemoryOverflowResult` 类型与 `transferMemoryOverflow`。
- `webui/src/components/settings/memory/MemorySpacesPanel.tsx` — 「整理热记忆」区块与「立即整理」按钮，回执显示转入条数与目标空间，无溢出时说明无需整理。
- `webui/src/components/settings/memory/MemorySection.tsx` — 默认页签改为「记忆空间」（承接原长期信息入口）。
- 测试：`webui/src/tests/memory-spaces.test.tsx`（+2）、`memory-presentation.test.tsx`（默认页签断言改为记忆空间）。

## 踩坑

- `MemoryLifecycle.for_workspace` 按 workspace 缓存单例，测试用不同 tmp 目录时投影会写进上一个用例的库；夹具里 `MemoryLifecycle._instances.clear()` 前后各清一次。
- 每次转存只移走当轮溢出量，剩余热条目仍可能超预算，所以「第二次一定 noop」不成立；断言改为「重复运行直到 noop，转存集合不重复，最终投影不超预算」。
- `settings_routes` → `teams.leader` → `agent` 存在既有循环导入；新路由测试若先被收集会报 `LeaderTurnContext`，改为测试内先导入 `nanobot.agent` 再导入路由。

## 测试摘要

- `uv run --no-sync pytest tests/memory tests/webui -q` → **2306 passed, 2 skipped, 1 failed**；失败仍是既有 `test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget`。
- 定向：`test_hot_overflow.py` 6 passed、`test_retrieval_spaces.py` 5 passed、`test_memory_spaces_api.py` 12 passed、`test_memory_overflow_route.py` 2 passed、`tests/memory/retrieval` 201 passed。
- 前端：`node node_modules/vitest/vitest.mjs run` → **2175 passed / 6 failed**，失败为既有 5 条（knowledge-experience 4、thread-composer 1）加 1 条既有 `thread-shell.test.tsx > recovers an uncommitted reset lineage`；记忆相关 69 passed。
- 类型检查：`tsc -p tsconfig.build.json --noEmit` 无新增报错。
- Lint：本次改动文件 `ruff check` 全通过。

## 待验证

- 真实网关下「立即整理」端到端：WS 写动作 → 转存 → `MEMORY.md` 刷新 → 下一次召回能取到空间里的条目。
- 索引补偿：转存把 `index_state` 置 `pending`，但仓库暂无 pending 重试队列，向量索引要等下次全量同步。
- 前端空间页签尚无深链接（URL 还原）实现，spec §7.1 列为 1b 交付项之一，本次仅完成默认页签切换。
