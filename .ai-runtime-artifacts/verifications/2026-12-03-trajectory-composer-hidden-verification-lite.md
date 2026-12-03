---
artifact: verification-lite
route: Tier 1 Leader 直做
skills:
  - verification-before-completion
source:
  - 用户："打开轨迹不要显示这个输入框"
created_at: 2026-12-03
tier: 1
---

# 轨迹页隐藏输入框 — 轻量验证（Tier 1）

## 范围

- `webui/src/components/thread/ThreadShell.tsx`：停止向 `TrajectoryPanel` 传 `composer`；底部 portal 输入区在轨迹视图下同步隐藏。
- `webui/src/components/thread/trajectory/TrajectoryPanel.tsx`：移除 `composer` prop 与渲染分支。
- `webui/src/preview/trajectory-preview.tsx`：轨迹预览页同步移除输入框。
- `webui/src/tests/thread-shell.test.tsx`：补充「切到轨迹后无消息输入框」断言。
- 路由判定：Tier 1（Leader 直做，4 个写文件 + 跑测试）

## 命令与结果

| 命令 | 结果 |
| --- | --- |
| `bun run test -- thread-shell.test.tsx` | 78 passed；随后 Vitest 写 `node_modules/.vite/vitest/results.json` 遇 EPERM（文件被占用），命令退出码 1，与断言无关 |
| `bunx tsc -p tsconfig.build.json --noEmit` | 通过（无输出） |
| `bunx eslint <changed files> --max-warnings 0` | 通过（无输出） |

## 未验证项

- 未连接真实 gateway 做浏览器人工验收；建议重启 WebUI/gateway 后切到「轨迹」确认输入区消失、切回「对话」后恢复。

## Next

- 任务完成 → 无需暂停（除非用户要求 commit/MR）
