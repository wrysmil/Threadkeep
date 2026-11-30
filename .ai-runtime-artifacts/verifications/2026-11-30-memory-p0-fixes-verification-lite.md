---
artifact: verification
route: Tier 1 Leader 直做
created_at: 2026-11-30
status: complete
scope: 3 个 P0 修复（技能名路径穿越 / 撤销合并误删 / 采纳绕过回测门禁）
verdict: PASS（构建受环境限制，见下）
---

# 记忆改造 P0 修复验证（verification-lite）

基准：`.ai-runtime-artifacts/reviews/2026-11-30-memory-evolution-and-spaces-code-review.md` 的 P0-1/P0-2/P0-3。

## 修复内容

### P0-1 技能名路径穿越

- `nanobot/agent/skill_evolution.py`：新增 `validate_skill_name`（拒绝空、`.`、`..`、`/`、`\`、`:` 与超过 64 字符）；`skill_dir` 先校验再 `resolve()`，并断言仍在 `<workspace>/skills/` 下。
- `nanobot/webui/memory_routes.py`：`_skill_name` 在路由层同步拒绝非法名称，直接返回 400。

### P0-2 撤销合并误删用户编辑副本

- `nanobot/memory/space_merge.py`：合并账本与副本 `metadata.merge` 记录 `content_sha256`，账本另记 `target_updated_at`；撤销只在「源指纹 + 正文哈希 + 更新时间」全部未变时删除，否则保留并计入 `conflicts`。
- 撤销返回值新增 `conflicts` / `conflict_ids`；前端 `SpaceMergePanel` 显示「已撤销 N 条；M 条副本被修改过，已保留」。
- `webui/src/lib/api.ts`：`revertMemoryMerge` 返回类型补齐冲突字段。

### P0-3 技能采纳绕过回测门禁

- `nanobot/memory/database.py`：schema v8，`skill_backtests` 新增 `candidate_sha256`，旧库 `ALTER TABLE` 补列。
- `nanobot/agent/skill_evolution.py`：回测落库候选正文哈希（去首尾空白后）；新增 `require_passing_backtest`：必须存在同候选哈希、`completed`、`not-worse` 且 `baseline_version` 等于当前版本的最近回测；`adopt_skill` 默认执行门禁，`rollback_skill` 跳过门禁；写入改为临时文件 + 原子替换，并在写前校验长度。
- `nanobot/webui/memory_api.py`：`adopt_skill_payload` 将 `ValueError` 映射为 409、`LookupError` 映射为 404。
- `webui/src/components/settings/memory/SkillsPanel.tsx`：记录回测时的候选文本；采纳按钮仅在「报告 accepted 且候选未改动」时可用；候选或技能切换即清空旧报告。

## 验证命令与结果

| 命令 | 结果 |
| --- | --- |
| `uv run --no-sync python -m pytest tests/agent/test_skill_evolution.py tests/webui/test_skill_evolution_api.py tests/memory/test_space_merge.py tests/webui/test_space_merge_api.py tests/memory/test_database.py tests/memory/test_vector_sync_state.py tests/memory/test_memory_spaces.py tests/webui/test_memory_spaces_api.py -q` | **87 passed** |
| `uv run --no-sync python -m pytest tests/memory tests/webui tests/agent/test_skill_evolution.py -q` | **2360 passed, 3 skipped, 1 failed**；唯一失败为既有 `tests/webui/test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget`（三份增量执行日志均在 HEAD 基线复现，与本改动无关） |
| `cd webui && node node_modules/vitest/vitest.mjs run src/tests/memory-skills.test.tsx src/tests/memory-space-merge.test.tsx src/tests/memory-spaces.test.tsx src/tests/memory-documents.test.tsx src/tests/save-memory-dialog.test.tsx src/tests/message-bubble.test.tsx` | **6 files / 71 tests passed**；进程退出码 1 仅因 vitest 结果缓存 `results.json` 写入 `EPERM`（环境问题） |
| `cd webui && node node_modules/typescript/bin/tsc -p tsconfig.build.json --noEmit` | **exit 0** |
| `node webui/node_modules/eslint/bin/eslint.js --config webui/eslint.config.js <5 个改动前端文件> --max-warnings 0` | **exit 0** |
| `uv run --no-sync ruff check <5 个改动后端文件>` | **All checks passed** |
| `uv run --no-sync basedpyright <5 个改动后端文件>` | 仍报 185 条既有类告警（`conn` 未注解、动态导入导致 `reportUnknownMemberType`）；本次新增代码沿用同一风格，已消除本次引入的 1 条 `reportUnnecessaryIsInstance`，未与 HEAD 基线逐条对比 |
| `cd webui && bun run build` | **失败于 esbuild 清理临时文件**：`remove ...esbuild-...: Access is denied.`（默认 Temp 与 `D:\tmp` 均复现）。`tsc` 已通过，Vite 完成 3100 模块转换，失败发生在产物清理阶段，判断为 Windows 环境权限/占用问题，非代码错误；**构建未取得完整通过证据** |

## 行为验证（新增测试）

- 路径穿越：`tests/agent/test_skill_evolution.py::test_skill_name_rejects_traversal`、`test_adopt_rejects_invalid_skill_name`；`tests/webui/test_skill_evolution_api.py` 的 handler 断言 `../outside` 返回 400。
- 采纳门禁：`test_adopt_requires_passing_backtest`、`test_adopt_rejects_stale_baseline`、`test_adopt_without_backtest_is_rejected`（409）、`test_adopt_rejects_regressed_candidate`（409）。
- 撤销保护：`test_revert_preserves_content_edited_copy`（真实 `update_memory` 改正文，`removed=1/conflicts=1`，副本保留）；原 metadata 替换用例仍通过。
- 前端门禁：`memory-skills.test.tsx` 覆盖回归后采纳禁用、通过后可采纳、候选修改后禁用；`memory-space-merge.test.tsx` 覆盖撤销冲突回执。

## 未覆盖 / 说明

- 本批次改动随本 commit 提交，尚未推送；工作区保留既有未跟踪产物。
- WebUI 生产构建因环境权限未通过，建议在 CI 或权限正常的终端复跑 `bun run build`。
- 仅修复 P0；审查报告中的 P1/P2（默认空间回填、空间条目热投影、转存预算、复盘调度、跨工作区 IDOR、i18n 等）未处理。
