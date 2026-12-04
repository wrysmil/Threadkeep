---
artifact: stack
route: superpowers:brainstorming
skills:
  - source-driven-development
skills_evidence:
  - C:/Users/Huangqh/.codex/plugins/cache/agent-skills/agent-skills/0.6.19/skills/source-driven-development/SKILL.md
source:
  - pyproject.toml
  - webui/package.json
created_at: 2026-12-03
---

# 记忆写入回执技术栈

基线为 `desktop-app-v2` 分支当前工作区（含未提交改动）。[后端依赖声明](../../pyproject.toml) · [前端依赖声明](../../webui/package.json)

| 组件 | 项目声明或本机实测 |
| --- | --- |
| 知序 Python 包 | `nanobot-ai 0.3.0`，Python `>=3.11` |
| WebUI | `zhixu-webui 0.1.0`，React `18.3.1`，TypeScript `5.7.2`，Vite `5.4.11`，Tailwind CSS `3.4.17`，Vitest `2.1.8` |
| 数据层 | 现有 SQLite（`memories` / `runtime_memory` / `scratchpad`），不新增依赖 |
| 传输层 | 现有 WebSocket `tool_events` 与 HTTP `/api/settings/memory/*`，不新增协议 |
| 本机命令环境 | Node.js `20.20.2`，`bun 1.4.5`（`webui` 的 `dev` / `build` / `test` 脚本可直接执行） |

本方案只复用现有运行时记忆、语义记忆与工作台快照能力，无需新增三方库。
