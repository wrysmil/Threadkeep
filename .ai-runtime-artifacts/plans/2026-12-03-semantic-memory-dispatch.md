---
artifact: dispatch
route: orchestration.dispatch
created_at: 2026-12-03
status: complete
plan: 2026-12-03-semantic-memory-plan.md
---

# 语义记忆任务调度

召回、关系、工具写入、WebUI API 和 WebUI 页面并行，均以接口契约为准。领导者负责旧入口兼容下线、集成、运行验证和最终对照。网关公共接线由 WebUI API 单元先完成，再由领导者移除旧路由；前端旧入口由页面单元统一处理。
