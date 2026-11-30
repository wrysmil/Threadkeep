# 记忆组 C（前端 IA / i18n）验证记录

- 日期：2026-11-30
- 分支：`feature/desktop-app`
- 基线提交：`b1f8aae6 fix(memory): 修复空间归属、热投影隔离与跨区校验`
- 范围：审查报告组 C——记忆中心信息架构、深链接、保存记忆目标/来源、技能条、合并约束、档案版本/筛选/导出、i18n
- 性质：纯 WebUI 变更，无后端改动；导出复用既有 `memory-document-export` 路由与 `export_document_payload`

## 1. 变更清单

### 记忆中心 IA 与深链接

- `webui/src/components/settings/memory/MemorySection.tsx`
  - 页签收编为 `spaces | hot | documents | episode | relation | evolution | skills | backtest`，移除独立 `semantic` 页签。
  - “记忆空间”页签同时渲染 `MemorySpacesPanel` 与“长期信息”`MemoryListView`，完成 spec §7.1 的“空间内长期信息列表”。
  - 支持 `#/memory?tab=<tab>` 深链接：挂载时读取 hash，切换页签时 `history.replaceState` 写回，并监听 `hashchange`。
  - 显示 `settings.runtime.workspace_path`（testid `memory-workspace`）。
- 新增 `webui/src/components/settings/memory/HotMemoryPanel.tsx`
  - 说明每轮注入的 MEMORY.md / USER.md 边界，提供“立即整理热记忆”与跳转记忆空间；回执显示转入条数与预算。
- 新增 `webui/src/components/settings/memory/BacktestPanel.tsx`
  - 聚合入口：跳转“技能进化”页签与 `#/settings?section=eval`，不另造第二套评测界面。

### 保存记忆

- `webui/src/components/thread/SaveMemoryDialog.tsx`
  - 目标三选一：热记忆 / 记忆空间 / 项目档案；空间目标才显示空间下拉，档案目标要求标题。
  - 记忆保存携带 `metadata.source_message_id` / `source_turn_id`，便于追溯来源回合。
  - `saving` 门禁保证重复点击只提交一次；成功后显示按目标区分的回执（记忆 id 或档案标题/id）。
- `webui/src/components/MessageBubble.tsx`
  - 传入 `sourceMessageId` / `sourceTurnId`。
  - 技能条改为逐个技能 `<a href="#/memory?tab=skills">`，title 使用 `thread.turnSkills.open`。
- `webui/src/lib/types.ts`
  - `UIMessage` 增加 `skills?: string[]`，移除组件内不安全类型断言。

### 空间合并约束

- `webui/src/components/settings/memory/SpaceMergePanel.tsx`
  - 源/目标下拉只列 `enabled` 空间。
  - 源或目标变更即清空预览与预览键，撤销回执同时清空。
  - “执行合并”必须存在当前源→目标组合的 dry-run 预览；否则禁用并提示“请先预览…”。

### 项目档案

- `webui/src/components/settings/memory/DocumentsPanel.tsx`
  - 搜索 250ms 防抖，避免逐键请求。
  - 新增状态筛选（全部/生效中/已归档），与关键词叠加。
  - 保存后重新拉取详情，用后端真实版本记录刷新历史，不再前端伪造版本行。
  - 版本历史渲染版本号、作者、备注、时间与正文预览。
  - 展示来源会话与来源回合（`document-source`）。
  - 新增 Markdown 导出：调用 `exportProjectDocument`，支持浏览器下载并显示 `document-export-receipt` 预览。
- `webui/src/lib/api.ts`
  - 新增 `exportProjectDocument(token, id)` → `GET /api/settings/memory/documents/export?id=...`。

### i18n

- `webui/src/i18n/locales/en/common.json`、`zh-CN/common.json`
  - 补齐 `settings.memory.{tabSpaces,tabHot,tabDocuments,tabEvolution,tabSkills,tabBacktest,longTermTitle,workspaceLabel,hot,backtest,spaces,documents,evolution,skills}` 与 `thread.{saveMemory,turnSkills}`。
- `zh-TW/common.json`
  - 同一批键提供繁体中文文案（含“專案檔案”“記憶空間”“熱記憶”等本地化术语）。
- `es/fr/id/ja/ko/pt-BR/vi`
  - 同一批键先对齐英文内容，满足 locale 形状门禁与 en 回退；后续可再做本地化翻译。
- `EvolutionPanel.tsx`
  - `confidence` 改为 `{{value}}` 插值，避免把数值拼进翻译键默认值。

## 2. 验证命令与结果

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| 定向 Vitest（6 文件） | `node node_modules/vitest/vitest.mjs run src/tests/memory-presentation.test.tsx src/tests/save-memory-dialog.test.tsx src/tests/memory-space-merge.test.tsx src/tests/memory-documents.test.tsx src/tests/message-bubble.test.tsx src/tests/memory-skills.test.tsx` | 6 文件 84 passed |
| 深链接新增用例 | `node node_modules/vitest/vitest.mjs run src/tests/memory-presentation.test.tsx` | 12 passed |
| i18n 门禁 | `node node_modules/vitest/vitest.mjs run src/tests/i18n.test.tsx` | 27 passed（10 locale 形状/插值一致） |
| 全量 WebUI | `node node_modules/vitest/vitest.mjs run` | 180 passed / 2 skipped（文件），2209 passed / 2 skipped（用例） |
| 类型检查 | `node node_modules/typescript/bin/tsc -p tsconfig.build.json --noEmit` | exit 0 |
| ESLint（改动文件） | `node webui/node_modules/eslint/bin/eslint.js --config webui/eslint.config.js --max-warnings 0 <改动文件>` | 仅 `MessageBubble.tsx` 4 个 `react-hooks/rules-of-hooks` 历史错误；组 C 新增/修改文件无新增告警 |
| 生产构建 | `bun run build` | tsc 通过；vite 完成 3102 modules transformed；在 esbuild 清理临时文件时报 `Access is denied`（Windows 环境问题，与 P0 批次一致），构建未完成 |

说明：

- Vitest 进程退出码为 1，原因是 `node_modules/.vite/vitest/results.json` 写入 `EPERM`，发生在全部用例通过之后；不影响用例结论。
- `MessageBubble.tsx` 的 hooks 规则错误位于既有早退之后的 hooks 调用，本次 diff 未改变该结构，列为既有问题。
- 生产构建失败点为 esbuild 删除 `%TEMP%/esbuild-*` 临时文件被拒绝，发生在 tsc 与模块转换之后，非本次代码错误；需在 CI 或普通终端复核。

## 3. 行为覆盖

- 页签：默认“记忆空间”选中；“长期信息”标题与列表同页；热记忆/回测面板可达。
- 深链接：`#/memory?tab=hot` 直接打开热记忆页签，并显示工作区路径。
- 保存：默认目标为记忆空间并选中默认空间；可切换热记忆/档案；档案缺标题时阻止保存；来源消息/回合写入 metadata；保存中重复点击只提交一次。
- 技能条：技能名渲染为链接，文本仍为“本回合技能 + 名称列表”。
- 合并：停用空间不出现在下拉；预览后执行可用；切换源空间后预览清空、执行禁用并显示提示；相同源/目标禁用。
- 档案：搜索防抖窗口内不重复请求；状态筛选与关键词叠加；保存后版本历史来自后端并显示新版本正文；来源字段展示；导出返回 Markdown 并显示回执。
- i18n：10 个 locale 键集与插值完全对齐；en/zh-CN/zh-TW 为真实文案。

## 4. 未覆盖 / 后续

- 组 B 自进化闭环（轨迹采集与调度、评测用例、草稿、回测执行器与证据、版本化采纳/回滚）未在本批次处理。
- 技能条当前只解决“名称 + 跳转记忆中心”；每个技能的采纳/回测状态徽标需要后端在 `turn_skills` 中附带状态字段，当前 payload 只有名称，未在本批次扩展。
- 其余 7 个 locale 的新记忆文案暂为英文，需后续翻译；运行时行为与 en 回退一致。
- 生产构建需在 CI/普通终端验证；本机受 Windows 临时文件权限限制。
- 未做浏览器级视觉验收（布局/密度/暗色主题）；本次以组件测试与类型检查为主。
- 档案导出在当前实现中同时触发浏览器下载与内联预览；若产品希望只下载或只预览，可在后续调整。
