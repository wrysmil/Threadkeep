---
artifact: implementation-dispatch
route: orchestration:dispatcher-workflow
plan: .ai-runtime-artifacts/plans/2026-12-03-project-documents-plan.md
skills:
  - orchestration
  - source-driven-development
  - api-and-interface-design
skills_evidence:
  - .claude/skills/orchestration/SKILL.md
  - .claude/skills/source-driven-development/SKILL.md
  - .claude/skills/api-and-interface-design/SKILL.md
source:
  - harness-kit/core/orchestration/dispatcher-workflow.md
  - .ai-runtime-artifacts/plans/2026-12-03-project-documents-plan.md
created_at: 2026-12-03
---

# 项目文档执行图

基线 `desktop-app-v2` 的 `5837b9c8`。按用户要求在当前分支开发。

| 工作单元 | 负责文件 | 并行与集成关系 |
| --- | --- | --- |
| WU-01 Markdown 与 SQLite 存储 | `nanobot/memory/project_document_store.py`、`project_documents.py` 和存储测试 | 独立推进，有待接入的工具与路由复用其接口 |
| WU-02 Agent 工具 | `nanobot/agent/tools/project_documents.py`、`nanobot/agent/loop.py` 和工具测试 | 先用契约及固定桩独立推进，集成验证依赖 WU-01 和 WU-05 |
| WU-03 Gateway | `nanobot/webui/project_documents_api.py`、记忆 settings 路由和线路测试 | 先用契约独立推进，真实读写依赖 WU-01 和 WU-05 |
| WU-04 管理页 | `webui/src/components/settings/memory/`、`api.ts`、翻译和交互测试 | 通过协议契约独立推进，浏览器验收接入 WU-03 |
| WU-05 项目身份 | `nanobot/memory/project_document_scopes.py`、`nanobot/workspace_identity.py` 和作用域测试 | Leader 负责，共供 WU-02 和 WU-03 使用 |
| WU-06 浏览器验收 | `verifications/assets/2026-12-03-project-documents/` | 隔离 Gateway 和浏览器可先装配，验收使用最终生产构建 |

各单元在同一 checkout 使用不相交的文件。HTTP、WebSocket 和 Agent 契约见[计划第 3 节](2026-12-03-project-documents-plan.md#3-接口契约)。全链路运行按计划第 6 节验收。

## Next

合并工作区内的实现后运行集体测试，并记录发现与修复。
