---
artifact: code-review
route: orchestration:dispatcher-workflow
source:
  - .ai-runtime-artifacts/plans/2026-12-03-project-documents-plan.md
  - .ai-runtime-artifacts/verifications/2026-12-03-project-documents-collective-test.md
created_at: 2026-12-03
---

# 项目文档代码审查

独立首轮审查发现了静态入口引入 Markdown vendor、详情只有只读入口、离开时丢草稿、冲突重试不能更新基准版本、预览保留媒体元素、使用量未呈现、孤儿清扫缺失日志，以及搜索片段超出字符上限。

| 修复 | 验证 |
| --- | --- |
| Markdown 预览复用原有懒加载模块，禁用 HTML，链接和图片使用文字输出 | 生产构建守卫及受限预览交互测试通过 |
| 提供编辑、归档确认、草稿离开确认、只读详情和容量反馈 | Chrome 真实流程及 Vitest 通过 |
| 按业务错误分流，冲突保留稿件，断连用原载荷和 requestId，刷新失败保留提交状态 | 版本冲突和超时的交互测试通过 |
| 清扫使用短超时独占事务，延期清理有日志。读取事务内保留原正文 | 并发读快照与提交失败回滚的测试通过 |
| 搜索片段含省略号最多 240 字符，长中文分页游标可读回 | 定向后端测试通过 |

Agent 入口从当前显式项目得到权限。Gateway 以登记项目校验读写，其他项目的文档 ID 与不存在的 ID 都返回未找到。Agent 搜索、认证 HTTP、认证 WebSocket 经过真实集成测试。
