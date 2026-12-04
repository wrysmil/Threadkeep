---
artifact: code-review
route: orchestration:dispatcher-workflow
created_at: 2026-12-04
review_type: security
verdict: APPROVE
---

# 混合记忆检索安全审查

- P2 已复核。WebUI 拒绝去除首尾空白后超过 200 字符的输入，返回 400。共享入口截取至 200 字符，词法入口为直接调用再次限长。回归覆盖接受边界、超限响应与查询截取。
- FTS 短语双引号转义后绑定，LIKE 转义通配符并绑定参数。工作区、类型和有效性条件由 SQLite 判定。
- 低分、非有限、越出工作区和失效的向量候选先剔除，再进入 RRF。向量批量回表沿用同一生效条件，诊断批次的结果仅用来区分丢弃原因。
- Agent 调用只记录实际返回条目的访问。WebUI 查询为只读。评测与审查使用临时数据库。

独立安全复核报告定向 19 项、扩展 61 项通过。全批最终回归记录在对应集体测试。
