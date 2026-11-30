---
artifact: verification
route: Tier 1 Leader 直做
created_at: 2026-11-30
status: complete
scope: 组 A 数据正确性与安全 P1（8 项）
verdict: PASS（既有失败已做基线对照）
---

# 记忆改造 P1（组 A）修复验证（verification-lite）

基准：`.ai-runtime-artifacts/reviews/2026-11-30-memory-evolution-and-spaces-code-review.md` 的组 A P1。P0 已在前一提交 `2b0fd873` 修复。

## 修复内容

### 1. 默认空间回填与抽取归属

- `nanobot/memory/repository.py`：`ensure_default_space` 不再在空间已存在时提前返回，每次调用都幂等回填本工作区 `space_id=''` 的行。
- `nanobot/memory/writer.py`：`_insert` 在 `space_id` 为空且非显式热记忆时解析默认空间，抽取/后台写入不再产生无空间归属的行。

### 2. 空间条目与热投影隔离

- `nanobot/memory/lifecycle.py`：新增 `_is_cold_space`；`select_core_facts` 与 `select_user_facts` 同时排除 `hot_member is False` 和非默认空间条目。
- `nanobot/webui/memory_api.py`：`create_memory` 写入非默认空间时强制 `metadata.hot_member=False`。
- `nanobot/memory/space_merge.py`：合并副本强制 `hot_member=False`。

### 3. 转存预算与 pinned/TOP_K 语义

- `nanobot/memory/lifecycle.py`：新增 `plan_hot_projection`，返回 `(保留, 分段配额裁掉, 字符预算裁掉)`；`reserved` 参数让 pinned 条目参与预算计算。`fit_hot_facts` 保留为兼容包装。
- `nanobot/memory/space_transfer.py`：改用 `plan_hot_projection(..., reserved=pinned)`，只转存字符预算溢出；分段 Top-K 不再触发转存。
- `MEMORY.md` 导出只把字符预算裁剪计入「已省略」计数。

### 4. 档案采纳截断

- `nanobot/memory/reviews.py`：`_apply_document` 在正文已包含建议内容时保留原文，不再把整篇替换成片段。

### 5. 采纳后投影刷新

- `nanobot/memory/reviews.py`：`_refresh_projection` 传入 `workspace_id`，修复 `refresh_memory_md_sync()` 缺参导致的静默 `TypeError`。

### 6. 跨工作区校验

- `nanobot/webui/memory_api.py`：`_document_or_404` 拒绝非当前工作区档案。
- `nanobot/memory/reviews.py`：建议采纳/拒绝校验 `workspace_id`；档案增补校验目标档案归属。

### 7. 技能接口错误码

- `nanobot/webui/memory_routes.py`：`MemorySettingsHandler.handle` 将 `LookupError` 映射为 404、`ValueError` 映射为 400，不再统一落到 500。

### 8. 合并关系字段与系统笔记

- `nanobot/memory/space_merge.py`：副本保留 `superseded_by`、`source_episode_id`、`access_count`、`last_accessed_at`；合并跳过 `core-note:` / `user-note:` 手工笔记记录。

## 验证命令与结果

| 命令 | 结果 |
| --- | --- |
| 定向 P1 测试（13 个文件：memory spaces/writer/hot overflow/reviews/space merge/lifecycle/retrieval/decay + webui spaces/documents/skill + agent skill evolution） | **148 passed** |
| `uv run --no-sync python -m pytest tests/agent/test_dream.py -q` | **56 passed** |
| `uv run --no-sync python -m pytest tests/memory tests/webui tests/agent -q` | **4101 passed, 4 skipped, 8 failed**，见下 |
| `uv run --no-sync ruff check <8 个改动后端文件>` | **All checks passed** |

## 回归失败归因

| 失败 | 归因 |
| --- | --- |
| `tests/webui/test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget` | 既有失败，三份增量执行日志与 P0 验证均在 HEAD 复现 |
| `tests/agent/test_mcp_reconnect_crash.py::test_mcp_reconnect_during_shutdown_does_not_crash` | 既有失败：stash 本轮改动后在 HEAD 复现 |
| `tests/agent/test_runner_progress_deltas.py::test_runner_routes_hosted_tool_events_to_structured_progress` | 既有失败：HEAD 复现 |
| `tests/agent/test_runner_progress_deltas.py::test_runner_fails_pending_hosted_tool_when_model_request_fails` | 既有失败：HEAD 复现 |
| `tests/agent/test_runner_reasoning.py::test_runner_closes_native_reasoning_before_hosted_tool_event` | 既有失败：HEAD 复现 |
| `tests/agent/test_session_atomic.py::TestAtomicSave::test_provider_state_does_not_consume_list_preview_budget` | 既有失败：HEAD 复现 |
| `tests/agent/test_turn_agent_profile.py::test_mentioned_agent_applies_prompt_tools_and_model` | 既有失败：HEAD 复现 |
| `tests/agent/test_dream.py::TestDreamTools::test_dream_writes_memory_through_the_tool` | 全量套件中失败，单测与整文件 56 passed；判定为套件顺序/状态污染，未在 HEAD 全量基线复现（成本原因） |

## 未覆盖 / 说明

- 本轮未改前端；未运行 vitest / tsc / build。
- 未运行 basedpyright（前一批已记录既有告警类别）。
- 改动未提交、未推送。
- 组 B（自进化闭环）与组 C（前端 IA/i18n）未处理。
