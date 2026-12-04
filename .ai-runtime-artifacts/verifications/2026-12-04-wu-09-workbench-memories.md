# WU-09 工作台运行时记忆展示 · 验证记录

- 提交：`67a574c9 feat(webui): 工作台展示运行时记忆条目`
- 变更：`session-workbench-api.ts`（`importance` / `branches` 类型与校验）、`workbench-context.tsx`（`kind === "working"` 增量渲染）、`workbench-memories.test.tsx`（3 个新用例）

## TDD 记录

- 红：新用例首次运行 `3 failed | 2 passed`，失败点为缺少 `critical`、`仅分支`、`User profile` 等文案。
- 绿：实现后目标用例 5 项全通过，既有长期记忆用例未改动。

## 验证命令与结果

```
cd webui
bunx vitest run --config vitest.local.config.ts src/tests/workbench-memories.test.tsx src/tests/session-workbench.test.tsx src/tests/session-workbench-live.test.tsx
→ 3 files / 17 tests passed

bunx tsc -p tsconfig.build.json --noEmit
→ exit 0，无输出

bunx eslint --config ../webui/eslint.config.js src/components/workbench/workbench-context.tsx src/components/workbench/session-workbench-api.ts src/tests/workbench-memories.test.tsx --max-warnings 0
→ exit 0

bunx vitest run --config vitest.local.config.ts src/tests/pane-workbench.test.tsx src/tests/workbench-model.test.ts src/tests/workbench-tab-bar.test.tsx
→ 3 files / 29 tests passed
```

## 覆盖点

- 徽章顺序：类型（工作记忆）→ 来源（用户画像 / 本项目工作规则）→ 重要度（critical / normal / low）→ 分支范围。
- `critical` 使用 amber 强调色（`text-amber-700 dark:text-amber-400`），`normal` / `low` 走中性徽章。
- `branches` 为空数组时省略分支范围；来源行同步显示「用户画像 / 本项目工作规则」。
- 长期记忆条目渲染未改动；页签计数仍为 `snapshot?.memories.length`。
- 中英文文案均覆盖，沿用 `text(zh, en)`。

## 未验证

- 未在真实浏览器做视觉截图验收（仅组件级 DOM 断言）。
