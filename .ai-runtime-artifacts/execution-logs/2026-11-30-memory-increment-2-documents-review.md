# 执行日志：记忆系统增量 2（项目档案 + 记忆复盘 + 建议审阅）

- 时间：2026-11-30
- 分支：feature/desktop-app
- 对应 spec：`.ai-runtime-artifacts/specs/2026-11-30-memory-evolution-and-spaces-spec.md` §3 / §6.1 / §7
- 范围：项目档案（Markdown + 版本 + 归档 + 检索 + 导出）、记忆复盘（只产建议）、建议审阅（采纳 / 拒绝）

## 落地内容

### 数据层
- `nanobot/memory/database.py`：schema v5，新增 `project_documents`、`project_document_versions`、`review_suggestions` 三表及索引。
- `nanobot/memory/models.py`：`ProjectDocument`、`ProjectDocumentVersion`、`ReviewSuggestion`。
- `nanobot/memory/documents.py`：档案 CRUD、乐观版本（`expected_version`）、归档/恢复、LIKE 检索、Markdown 导出。
- `nanobot/memory/reviews.py`：建议去重写入（`workspace_id + dedupe_key` 唯一）、`heuristic_memory_review`、`run_memory_review`、采纳/拒绝；采纳写入带 provenance `generation_method=review`，采纳后刷新 MEMORY.md 投影。

### 接口层
- `nanobot/webui/memory_api.py`：档案与建议的 payload 转换（含 404/409 映射）。
- `nanobot/webui/memory_routes.py`：11 个新 action（`memory-documents`、`memory-document-*`、`memory-suggestions`、`memory-review-run`、`memory-suggestion-accept|reject`）。
- `nanobot/webui/settings_routes.py`：新增读/写路径登记与 mutation 白名单。
- `nanobot/webui/gateway_services.py`：`build_memory_operations` 真实接线。
- `nanobot/webui/ws_http.py`：`memory.document.*` / `memory.review.run` / `memory.suggestion.*` 写动作映射。

### 前端
- `webui/src/lib/types.ts` / `api.ts`：档案与建议的类型与客户端方法。
- `webui/src/components/settings/memory/DocumentsPanel.tsx`：新建、搜索、归档/恢复、编辑并保存新版本（带 `expected_version`）。
- `webui/src/components/settings/memory/EvolutionPanel.tsx`：录入决策/纠正 → 生成建议 → 采纳 / 拒绝。
- `webui/src/components/settings/memory/MemorySection.tsx`：页签扩为「记忆空间 / 项目档案 / 长期信息 / 对话记录 / 关系 / 自进化」。

## 验证
- `uv run --no-sync pytest tests/memory tests/webui -q` → 2324 passed, 2 skipped, 1 failed。
  - 唯一失败为既有基线问题：`tests/webui/test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget`（HEAD 同样失败）。
- `uv run --no-sync ruff check`（改动目录）→ 仅剩 `nanobot/memory/__init__.py` 既有 3 条 F401。
- `cd webui && node node_modules/vitest/vitest.mjs run src/tests/memory-documents.test.tsx src/tests/memory-presentation.test.tsx src/tests/memory-spaces.test.tsx src/tests/save-memory-dialog.test.tsx` → 28 passed。
- `tsc -p tsconfig.build.json --noEmit` → 仅剩既有 `webui/src/lib/remark-tex-math.ts` 缺依赖报错。

## 已知缺口
- 复盘目前只有启发式生成器（决策/纠正 → 建议），LLM 生成器与「空闲 30s / 同类 5min」调度尚未接入 loop。
- 档案检索为 SQL LIKE，未接向量索引；档案未参与联合召回。
- 结论：增量 2 的存储、接口、界面闭环已完成；自动调度与语义检索留到后续增量。
