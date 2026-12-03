---
artifact: verification-lite
route: leader-direct
skills:
  - source-driven-development
  - verification-before-completion
  - agent-browser
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
  - .claude/skills/verification-before-completion/SKILL.md
  - C:/Users/Huangqh/.agents/skills/agent-browser/SKILL.md
source:
  - 继续完成记忆审查、提取和写满后的处理
  - https://github.com/omdsh-dev/dsh-mnemon
created_at: 2026-12-03
tier: 1
baseline: 092c0b82
status: passed-with-known-baseline-findings
---

# 记忆审查、提取和容量维护验证

验证在 `harness/wt-2026-12-03-memory-write-review` 工作树执行。覆盖正常聊天入口、空闲审查准入、禁写、取消、原文证据、项目与分支归属，以及容量处理和回滚。

## 已实现行为

| 层级 | 上限 | 超限处理 |
| --- | --- | --- |
| 用户画像 | 4 KiB | 合并同适用范围、正文完全相同的旧条目。仍放不下时保留旧数据，拒绝本次写入。 |
| 工作规则 | 每个范围 10 KiB | 先将低重要度旧条目移到同一工作区的语义记忆，原文仍可召回。关键规则、分支限定规则和本次写入受保护。下沉与写入共用事务。 |
| 项目文档 | 每工作区 10 MiB、500 份活跃文档、单篇正文 256 KiB | 管理工具写入时按最近访问时间归档旧文档，保护正在更新的文档。普通创建和后台创建超限时拒绝。归档和新写入共用索引事务。 |

容量错误通过 WebSocket 返回机器可读错误码：

- `409 RUNTIME_MEMORY_CAPACITY_EXCEEDED`
- `400 RUNTIME_MEMORY_INVALID`

前端显示服务端中文提示，并保留旧数据。页面实测显示“4298 字节，上限 4096 字节”，没有显示通用 `500 WebUI mutation failed`。证据位于：

- `D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/memory-live/screenshot-capacity.png`
- `D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/memory-live/screenshot-title-search.png`

## 真实验证

真实模型后台写入、项目文档提取、标题检索、禁写和取消结果见 `2026-12-03-memory-live-cases.md`。

本轮真实运行中修复了三处实现问题：

1. 审查模型返回单元素数组时，候选被误判为非对象。现已兼容单元素数组和字符串数组形式的 `query`。
2. 标题命中只返回标题行，单次工具调用无法取得正文关键内容。现已返回标题下方连续正文预览并标注真实起止行。
3. WebSocket 回执缺少错误码透传，前端无法区分容量拒绝和通用故障。现已补齐后端、客户端类型和页面提示链路。

## 自动化验证

| 检查 | 结果 |
| --- | --- |
| `pytest tests/memory tests/webui/test_project_documents_agent_roundtrip.py tests/webui/test_runtime_memory_ws_error.py tests/agent/test_turn_hooks.py -q` | 1142 passed，10 个既有 aiohttp `NotAppKeyWarning`。首次未预载 NumPy 时触发 `pytest.approx` 半初始化竞态，实值 300.0 正确；按已记录方法预载 NumPy 后整组通过 |
| `bun run test -- src/tests/runtime-memory-view.test.tsx --no-cache` | 13 passed |
| `bun run build` | 通过。首次构建发现 `WebUIMutationError.code` 类型遗漏，修复后 TypeScript 和 Vite 构建通过。另有既有 chunk 体积和 manualChunks 警告。 |
| 本轮 WebUI 文件定向 ESLint | 通过 |
| 本轮 Python 文件定向 `ruff check --no-cache` | 通过 |
| 核心改动模块 `basedpyright` | 0 errors |
| `git diff --check` | 通过 |

## 基线问题

- 全量 WebUI ESLint 仍有 7 个错误，分布在 `MessageBubble.tsx`、`evaluation-status.tsx`、`ThreadWelcome.tsx` 和 `browser-url.ts`。主检出复现相同错误，本轮文件定向检查通过。
- 全量 Ruff 仍有 4 个未改动文件的导入排序或导出问题。
- 全量 basedpyright 受项目现有配置和依赖解析影响存在大量基线报错。使用项目虚拟环境的 Python 路径后，本轮 7 个核心改动模块为 0 errors。
- Vite 构建仍有既有 chunk 体积和 manualChunks 警告，不影响本次构建成功。

## 交付状态

变更留在独立工作树，未提交、未推送、未合入主工作区。用户原先运行的 `8765/5173` 服务未改动，本轮 `18765/18766` 隔离网关在验证后关闭。
