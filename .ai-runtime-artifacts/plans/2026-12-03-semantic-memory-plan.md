---
artifact: plan
route: superpowers:writing-plans
created_at: 2026-12-03
status: complete
approved: true
spec: ../specs/2026-12-03-semantic-memory-implementation.md
contracts: ../contracts/2026-12-03-contract-semantic-memory.md
dispatch: 2026-12-03-semantic-memory-dispatch.md
---

# 语义记忆实施计划

目标是让语义记忆在 Agent 工具和记忆中心共享可回溯、可管理的真实证据。每个工作单元先写有针对性的失败用例，再实现、复测并交叉验收。

1. 召回服务。新增共享召回函数与 `memory_recall`，测试真实 ID、中文候选、模式、分类以及工作区过滤。
2. 关系服务。增量创建外键边表并接入 `memory_link`、`memory_related`，测试旧库升级、幂等、双向查询、隔离和软失效过滤。
3. 写入工具。复用既有写流程实现 `memory_remember` 与 `memory_forget`，测试旧档案兼容、确认令牌、并发和证据抑制。
4. WebUI API。接通检索、图谱、关联和实体，测试认证路由、错误状态与作用域。
5. WebUI。实现 DSH 参照的四页签和记忆 CRUD，测试用真实接口契约替换原关系页及情节入口，验证桌面与窄屏。
6. 兼容下线。停止情节和旧草稿的运行时读写，移除管理路由与活跃评测声明，验证 SQLite 升级和旧数据安全。
7. 集成。跑记忆定向套件、静态检查和构建，在真实浏览器检查正常入口，记录验证结果。

## Next

执行上述工作单元，完成集体验收。
