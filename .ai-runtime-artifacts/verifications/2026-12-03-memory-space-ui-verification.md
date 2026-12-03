---
artifact: verification
route: orchestration.collective-closeout
created_at: 2026-12-03
verdict: pass
---

# 记忆空间 UI 与工具链路浏览器验证

浏览器：Playwright Chromium 153（外部 Chromium，非内置预览）。服务：`nanobot gateway`（:8765，health ok）+ `vite`（:5173）。
脚本：`.ai-runtime-artifacts/verifications/2026-12-03-memory-space-e2e.py`
截图：`.ai-runtime-artifacts/verifications/e2e-memory-space/`

## 检查结果

| 检查 | 结果 |
| --- | --- |
| 登录 / WebSocket | 通过（导航栏渲染，WS ready，无鉴权错误） |
| 记忆空间四个页签（概览 / 检索 / 内容 / 实体） | 通过，逐个切换无异常 |
| 检索链路 | 通过，「回滚」返回 10 张记忆卡片 |
| 记忆卡片按钮 | 通过：查看关联、复制 ID、忘记 → 确认弹窗 → 取消，数据未被删 |
| 写入闭环 | 通过：存入记忆 → 内容页可见 → 删除 → 条目消失 |
| 项目文档默认工作区 | 通过：自动选中第一个项目「高德打车电子发票」，不再停在「选择项目」空态 |
| 项目文档详情面板 | 通过：新排版（状态 / 修订 / 大小摘要、托管路径与哈希规格表、来源路径、带图标复制按钮）渲染正确 |
| Agent 对话调用记忆工具 | 通过：网关日志 `Tool call: memory_space_recall({"query": "生产回滚流程 负责人", "mode": "smart", "limit": 20})`，回答给出负责人「墨白」与三步回滚流程 |
| 页面 JS 异常 | 无（page_errors 为空） |
| 接口 4xx/5xx | 1 条：`GET /api/sessions/websocket:<临时会话>/workbench` → 404 |

## 关于 404

该 404 由前端为一个尚未落盘的临时 websocket 会话请求工作台投影引起：网关对
`/api/sessions/{key}/workbench` 在会话不存在时返回 404「session not found」。
打开已存在的会话时同一接口返回 200，属既有边界行为，与本次记忆工具改动无关。

## 回归

- `webui/src/tests/project-documents-view.test.tsx`（7）、`semantic-memory-view.test.tsx`（1）、`generic-tool-model.test.ts`（38）全绿。
- `tests/webui/test_project_documents_routes.py` + `test_project_documents_agent_roundtrip.py`（9）通过。
- `tsc --noEmit` 对改动文件无新增诊断；`vite build` 成功。
