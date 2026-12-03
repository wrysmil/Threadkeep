---
artifact: verification-lite
route: leader-direct
skills:
  - systematic-debugging
  - test-driven-development
  - verification-before-completion
  - agent-browser
skills_evidence:
  - C:/Users/Huangqh/.codex/skills/systematic-debugging/SKILL.md
  - C:/Users/Huangqh/.codex/skills/test-driven-development/SKILL.md
  - .claude/skills/verification-before-completion/SKILL.md
  - C:/Users/Huangqh/.agents/skills/agent-browser/SKILL.md
source:
  - 工具执行中应在结果返回前出现，不能只显示完成结果
created_at: 2026-12-03
tier: 1
status: passed
---

# WebUI 工具开始状态验证

## 根因

`channels.sendToolHints=false` 会由通道管理器统一过滤带 `tool_hint` 标记的进度事件。开始事件带此标记，因此被丢弃；完成事件不带标记，仍能显示。表现就是结果先出现，执行中状态缺失。

## 修复

`WebSocketChannel` 现在声明自己的进度传输默认值为 `(True, True)`。WebUI 不再受其他聊天渠道的工具提示开关影响；`channels.websocket.sendToolHints=false` 仍可作为 WebUI 局部显式关闭项。

## 验证

| 项目 | 结果 |
| --- | --- |
| 失败测试先行 | `assert None == (True, True)`，确认修复前失败 |
| WebSocket 与通道管理器测试 | `224 passed` |
| Ruff | `All checks passed!` |
| basedpyright | `0 errors, 0 warnings, 0 notes` |
| WebUI TypeScript 与生产构建 | 通过；保留既有循环 chunk、旧 browserslist 与体积警告 |
| `git diff --check` | 通过 |

真实 DeepSeek 对话触发 `exec` 命令执行 120 秒。浏览器在结果返回前显示“处理中”和带旋转状态的“终端命令”，截图为：

`2026-12-03-tool-start-running-evidence.png`

同一会话的 WebUI 事件记录依次出现：

1. `tool_hint` / `start` / `exec`
2. `progress` / `end` / `exec`

120 秒命令完成后，页面正常显示工具返回值和最终回复。

## 未纳入本次修复

扩大到 `tests/agent/test_runner_progress_deltas.py` 后，出现 2 个既有失败：测试代码 mock 的 `trace_capture.tool_requested` 不接受生产代码已传入的 `origin` 参数。该失败与本通道过滤修复无关，未改动。
