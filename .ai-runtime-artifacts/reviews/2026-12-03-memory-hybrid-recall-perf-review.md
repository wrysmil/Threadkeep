---
artifact: code-review
route: orchestration:dispatcher-workflow
created_at: 2026-12-04
review_type: performance
verdict: APPROVE
---

# 混合记忆检索性能审查

同一个临时 SQLite 库、索引和查询窗口，20,000 条记录，LIKE 的两种词数配置各测 24 次。无命中、低频命中和常见词的配对加速约 4.0–4.5 倍。无命中查询 P95 为 398.7 → 106.9 ms。字面分支仍可能扫描工作区范围。混合技术查询启用精确边界校验时，另一次同库对照的中位耗时约 60 → 100 ms。

向量回表由逐条查询合并为一批，诊断需要时最多再发一批。旧的 SQL `IN` 会被 SQLite 的类型索引拖慢。候选 ID 驱动 `CROSS JOIN` 后，60 条候选在 20,000 行合成库的批量读取中位数从 15.10 ms 降到 0.60 ms，ID 集合一致。FTS5 使用按查询配置权重的隐藏 rank 列，工作区过滤下依然由 FTS 虚表驱动，排序计划无临时 B-tree。

最终适配器同库对照中，60 个干净候选、返回 20 条时由 20 次回表降到 1 次，P95 为 7.39 → 4.24 ms。加入 6 个无效候选后由 32 次降到 2 次，P95 为 12.72 → 5.47 ms。对照隔离了向量推理与词法检索时间。

Chroma 1.5.9 实测涵盖跨范围向量、缺少 metadata 的合法旧向量和过期记录占窗口。放宽的预取最多增加 50 条，SQLite 回表后恢复融合窗口。补查仍有全局窗口上限，条目密集时会存在旧向量漏召回。

复现脚本与同轮 JSON 结果位于 `.ai-runtime-artifacts/verifications/2026-12-04-memory-hybrid-recall-side-benchmark.py` 和同名 JSON。
