---
artifact: implementation-dispatch
route: orchestration:dispatcher-workflow
plan: .ai-runtime-artifacts/plans/2026-12-03-memory-hybrid-recall-plan.md
skills:
  - writing-plans
skills_evidence:
  - C:/Users/Huangqh/.codex/skills/writing-plans/SKILL.md
source:
  - harness-kit/core/orchestration/dispatcher-workflow.md
  - .ai-runtime-artifacts/plans/2026-12-03-memory-hybrid-recall-plan.md
created_at: 2026-12-03
status: completed
---

# 知序按需记忆检索执行图

工作单元的执行步骤与验收命令以主计划为准。实现时使用本批共用的隔离工作树，按文件归属合并，用户审批计划后再分派。

| 阶段 | 单元 | 文件所有权 | 依赖 | 完成条件 |
| --- | --- | --- | --- | --- |
| GROUP-1 | WU-01 共享词法排序 | `nanobot/memory/repository.py`、`tests/memory/test_repository_bm25.py`、`tests/memory/test_fts_workspace_filter_plan.py` | 无 | FTS5 加权、字面补召回和新鲜度排序通过仓库与 SQL 查询计划回归。 |
| GROUP-2 | WU-02 向量质量门槛与 RRF | `nanobot/memory/retrieval/store_adapter.py`、`nanobot/memory/vector/store.py`、现有融合与降级用例 | WU-01 | 向量在融合前通过相关度和有效性检验，RRF 及现有结果字段兼容。 |
| GROUP-2 | WU-03 Agent 和 WebUI 入口 | `nanobot/memory/semantic_recall.py`、`nanobot/skills/memory/SKILL.md`、现有语义召回及 WebUI 用例 | WU-01，可与 WU-02 并行编辑；两路联调等待 WU-02 | 两个入口共用词法，旧正文和带 Markdown 的正文均可读，`basic` 契约兼容。 |
| GROUP-3 | WU-04 基线对照和交付验收 | 评测与验证产物 | WU-02、WU-03 | 两个真实入口通过，回归指标、独立阈值对照和副作用检查均有实测证据。 |

WU-01 至 WU-03 使用编码角色，WU-04 使用验证角色。共享函数契约见主计划第二、三节。GROUP-2 不交叉改写文件，完整联调后再收集验收结果。

## 执行记录

用户已批准并行实现。四个单元均已进入联调或验证，执行与审查结果记录在对应的执行日志和集体测试中。
