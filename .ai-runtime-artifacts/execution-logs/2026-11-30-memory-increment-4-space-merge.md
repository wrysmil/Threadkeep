# 增量 4 执行日志：记忆空间实体合并与撤销

日期：2026-11-30
分支：feature/desktop-app
规格：`.ai-runtime-artifacts/specs/2026-11-30-memory-evolution-and-spaces-spec.md` §5

## 目标

- 把源空间的记忆合并到目标空间：先预览、再执行。
- 保留源空间数据（不删除、不停用），只做复制。
- 幂等：重复执行同一次合并不产生重复副本。
- 账本化：每次合并落一条记录，可撤销；撤销只删该次运行创建的副本。

## 实现

### 领域层

- `nanobot/memory/space_merge.py`
  - `merge_spaces(services, *, source_space_id, target_space_id, dry_run=True) -> MergeReport`
    - 校验：两空间存在、同工作区、互不相同、目标启用。
    - 去重：目标空间已有同内容记忆 → `deduped`；已导入过同一 `source_memory_id` → `deduped`。
    - 执行：复制记忆（`source='space_merge'`、`metadata.merge={source_space_id, source_memory_id, merged_at}`、`index_state='pending'`），写 `space_merge_runs` 账本。
  - `list_merge_runs(conn, *, workspace_id, limit=20)`
  - `revert_merge(services, run_id)`：只删「仍是原样副本」的条目（`metadata.merge.source_memory_id` 匹配），被用户改过的副本保留；记录置 `reverted`。
- `nanobot/memory/database.py`：schema v7，新增 `space_merge_runs` 与 `idx_space_merge_runs_scope`。

### WebUI 后端

- `nanobot/webui/memory_api.py`：`merge_spaces_payload`、`list_merge_runs_payload`、`revert_merge_payload`（400/404/409 语义）。
- `nanobot/webui/memory_routes.py`：`memory-space-merge`、`memory-space-merges`、`memory-space-merge-revert` 三个 action，`_as_bool` 解析 `dry_run`。
- `nanobot/webui/settings_routes.py`：`/api/settings/memory/spaces/merge{,s,/revert}`；merge 与 revert 进写路径白名单。
- `nanobot/webui/gateway_services.py`：三个 partial。
- `nanobot/webui/ws_http.py`：`memory.space.merge`、`memory.space.mergeRevert`。

### 前端

- `webui/src/components/settings/memory/SpaceMergePanel.tsx`：源/目标下拉、预览、执行合并、合并历史与撤销、回执文案（`data-testid="memory-merge-receipt"`）。
- `MemorySpacesPanel.tsx`：在「整理热记忆」之后挂载 `<SpaceMergePanel spaces={spaces} onMerged={load} />`。
- `webui/src/lib/types.ts` / `api.ts`：`MemoryMerge*` 类型与 `mergeMemorySpaces`、`listMemoryMergeRuns`、`revertMemoryMerge`。

## 测试

新增：

- `tests/memory/test_space_merge.py`（7）：预览不落库、复制且保留源、幂等（二次 created 0）、撤销只删副本、改过的副本保留、参数校验、deduped 记录目标 id。
- `tests/webui/test_space_merge_api.py`（6）：预览/执行/撤销 payload、缺空间 400、未知空间 404、未知运行 404、路由登记。
- `webui/src/tests/memory-space-merge.test.tsx`（4）：预览回执、执行后刷新历史、撤销调用、同空间禁用。

调整：

- `webui/src/tests/memory-spaces.test.tsx`：合并面板的下拉会渲染同名空间，断言由 `findByText` 改为 `findAllByText`；补 `listMemoryMergeRuns` 等 mock。
- `tests/memory/test_database.py`、`tests/memory/test_vector_sync_state.py`：schema 版本断言 6 → 7。

## 验证结果

- `uv run --no-sync pytest tests/memory tests/webui tests/agent/test_skill_evolution.py -q`
  → 2354 passed / 2 skipped / 1 failed。唯一失败为既有问题
  `tests/webui/test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget`（HEAD 基线同样失败）。
- `node node_modules/vitest/vitest.mjs run`（记忆相关 6 个文件）→ 72 passed。
- `tsc -p tsconfig.build.json --noEmit` → 仅剩既有 `webui/src/lib/remark-tex-math.ts` 缺依赖报错。
- `ruff check` 改动文件 → 全通过。

## 已知限制

- 合并只复制，不移动，也不自动停用源空间；停用仍需用户手动操作（符合「保留源」的设计）。
- 副本 `index_state='pending'`，向量索引要等下一次同步；仓库暂无 pending 重试队列（与增量 1b 转存同源问题）。
- 单次合并上限 5000 条，超出报错要求分批。

## 后续

- spec §5 的「实体级合并（同实体记忆归并）」仍是后置项，本次只实现空间级复制合并。
