---
artifact: review
route: orchestration:dispatcher-workflow
review_type: code-correctness
created_at: 2026-12-04
status: completed-with-local-review
---

# 历史记忆字段回填代码正确性审查

独立代码审查 Agent 因外部模型积分不足中断，未返回结论。Leader 改为完成本地
正确性复核，并以测试补齐证据。

## 本地复核

| 检查 | 结果 |
| --- | --- |
| 候选查询 | 只取缺失字段、按重要度和时间排序、默认当前工作区、默认排除失效记忆。 |
| 字段校验 | 长度、控制字符、置信度范围、主谓不同、主语逐字出现和 Markdown 标题拒绝均有测试。 |
| LLM 解析 | 严格 JSON、未知 ID、重复 ID、非字符串字段和非法置信度均有测试或受控处理。 |
| 写回一致性 | dry-run 后正文、类型、tags、工作区或有效性变化会跳过，不会覆盖。 |
| 事务与备份 | `BEGIN IMMEDIATE` 先取写锁，再备份；并发写被测试拒绝。 |
| FTS | apply 前强制校验表和三个触发器；写回后用列限定查询验证索引。 |
| Schema | 缺列、缺 FTS 表或触发器返回受控错误，不修改数据。 |

## 结论

本地正确性复核通过。外部 Agent 审查未完成这一事实已明确披露。
