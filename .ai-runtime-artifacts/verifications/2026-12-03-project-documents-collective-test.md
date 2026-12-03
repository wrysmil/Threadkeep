---
artifact: collective-test
route: orchestration:dispatcher-workflow
skills: [verification-before-completion]
skills_evidence: [~/.agents/skills/verification-before-completion/SKILL.md]
source:
  - .ai-runtime-artifacts/plans/2026-12-03-project-documents-plan.md
  - harness-kit/project.verification.md
created_at: 2026-12-03
verdict: PASS
---

# 项目文档集体验证

功能验收在当前 `desktop-app-v2` 进行，基线对照为 `5837b9c8`。

| 检查 | 实测结果 |
| --- | --- |
| 项目文档后端、Agent、Gateway、现有记忆路由及工作区身份定向 pytest | 64 通过。覆盖跨项目访问拒绝、归档过滤、并行同请求只保存一次、版本冲突、旧读快照、事务回滚、长中文游标、片段长度以及真实 socket 往返。 |
| 项目文档 API、管理页与现有 Markdown 渲染 Vitest | 54 通过。覆盖实际按钮交互、工作区切换、草稿冲突、超时幂等重试、保存后刷新失败和归档只读。 |
| 新增 Python 模块 basedpyright 与上下游改动 Ruff | 新增模块 0 错误。项目文档相关变更 Ruff 通过。 |
| WebUI ESLint 定向检查 | 项目文档组件、记忆入口、Markdown renderer、API 和项目文档用例通过。 |
| TypeScript + Vite 生产构建 | 通过。项目文档页按需加载，入口 chunk 检查通过。 |
| 真实 Chrome 与隔离 Gateway | 中文环境完成选择项目、新建、预览、保存、编辑、归档、归档只读和跨项目隔离。桌面与 360 px 截图见浏览器记录。 |

## 双向链路

`tests/webui/test_project_documents_agent_roundtrip.py` 启动真实 Gateway socket，用认证 WebSocket 创建 Markdown，运行真实主 Agent 和固定响应 provider。Agent 在项目 A 查询收到匹配行，项目 B 查询返回空列表。随后在项目 A 同轮调用 `document_manage(action=create)`，结果可从认证 HTTP 读取。测试同时验证未认证读取、直接 HTTP 写入、跨项目归档及记忆关闭／重新打开时的工具可见性。[浏览器记录](assets/2026-12-03-project-documents/browser-smoke.md)

## 仓库基线结果

- 后端 `pytest tests/memory tests/agent/tools tests/webui` 为 2,532 通过、2 跳过、1 失败。会话列表的 provider state 预览用例在 `5837b9c8` 单独复现。
- WebUI `npm run test` 为 2,190 通过、2 跳过、2 失败。语言资源形状和旧记忆页搜索框两个用例在 `5837b9c8` 同样失败。
- 全仓 WebUI ESLint 的 7 项错误与基线一致。全仓 Python Ruff 与 basedpyright 在基线已存在报错，项目文档采用定向检查。
- 浏览器测试使用 macOS Chrome 和隔离数据。Windows 和 Linux 桌面打包未实测。

## 管理增删改查和视觉修订复验

最终版本后端定向 64 项、前端定向 54 项通过，相关 Ruff、basedpyright、ESLint 和生产构建通过。真实 Chrome 使用隔离 Gateway 实测 20 次文档 HTTP 读取成功，四个 WebSocket 写入分别回执 `created`、`updated`、`archived`、`deleted`。同时验证搜索无匹配、来源路径保存回显、另一个工作区为空、归档后编辑入口消失、取消删除不发写请求、确认删除后刷新仍为空、归档切换和移动端无横向溢出。页面运行时异常为 0。[浏览器执行记录](assets/2026-12-03-project-documents/browser-smoke.md)
