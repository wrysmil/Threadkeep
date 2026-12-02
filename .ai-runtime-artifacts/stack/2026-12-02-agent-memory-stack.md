---
artifact: stack
route: superpowers:brainstorming
skills:
  - source-driven-development
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
source:
  - pyproject.toml
  - webui/package.json
created_at: 2026-12-02
---

# Agent 记忆改造技术栈

基线为 `desktop-app-v2` 分支的 `3c897359`。[后端依赖声明](../../pyproject.toml) · [前端依赖声明](../../webui/package.json)

| 组件 | 项目要求或本机实测 |
| --- | --- |
| 知序 Python 包 | `nanobot-ai 0.3.0`，Python `>=3.11` |
| 本机 Python 环境 | Python `3.13.9`，SQLite `3.52.0`，Pydantic `2.13.5`，pytest `9.1.1` |
| WebUI | `zhixu-webui 0.1.0`，React `18.3.1`，TypeScript `5.9.3`，Vite `5.4.21`，Tailwind CSS `3.4.19`，Vitest `2.1.9` |
| 前端运行入口 | 本机命令环境有 Node.js `24.13.0`。`bun` 在当前 PATH 中不可用，可用 Node 执行已安装的测试和构建脚本。 |

首阶段复用 SQLite、现有 Agent 工具注册器和 WebUI 记忆中心。相关版本均来自本机已安装依赖，Python 最低兼容版本以项目声明为准。