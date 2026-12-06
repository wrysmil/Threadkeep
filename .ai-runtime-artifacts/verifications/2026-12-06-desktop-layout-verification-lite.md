---
artifact: verification-lite
route: leader-direct
skills:
  - verification-before-completion
  - agent-browser
skills_evidence:
  - ~/.agents/skills/verification-before-completion/SKILL.md
  - ~/.agents/skills/agent-browser/SKILL.md
source:
  - 用户提供三张参考图，要求调整 Threadkeep 桌面版及会话收起入口。
created_at: 2026-12-06
tier: 1
---

# 桌面版布局与会话栏开关验证

- macOS Electron 使用本地网关与生产资源。会话栏开关由距视口顶部 835 px 移至 64 px。同一个按钮用 Enter 收起和展开，键盘焦点留在按钮上，收起期间会话列表为 `inert`。
- 新会话的项目、团队和运行位置选项在输入框上方，间距为 8 px。将视口缩至 1100 × 580 并应用深色样式后，导航滚动时仍可使用开关，输入区顺序保持正确。
- `npm run build` 通过。修改的 React 组件通过 ESLint，`git diff --check` 通过。全量 ESLint 在四个未修改文件中报告 7 处错误。
- `npm test` 为 2227 项通过、2 项跳过、3 项失败。在当前提交的干净快照上复跑，主题启动、繁体中文资源完整性和语义记忆页面三项失败均复现。导航、应用布局、窄屏和输入框相关测试通过。
- 本次未在 Windows 上启动桌面窗口。

## 移除窗口内菜单

- 回归测试先复现「文件、编辑、视图、帮助」仍显示，移除后应用布局 70 项与导航 21 项测试全部通过。
- macOS Electron 加载新版资源后，确认窗口内菜单已移除，标题栏保留拖动区域。实测会话收起和展开、窗口最大化和还原。最小化和关闭按钮仍显示。
- 生产构建、改动文件的 ESLint 和 `git diff --check` 通过。全量测试和 lint 的失败项与上轮一致。

## macOS 原生标题栏

- macOS Electron 使用隐藏标题栏和系统红黄绿按钮。通过系统辅助功能树确认关闭、最小化、全屏三个原生控件从左到右处于同一行。
- 实测会话开关位于标题栏，展开和收起时与窗口按钮同一高度。连续切换后键盘焦点留在同一个开关，原侧栏入口已隐藏。
- 前端生产构建、改动文件 ESLint、Electron 语法检查、4 项桌面测试及 `git diff --check` 通过。WebUI 应用布局 70 项及导航 21 项全过。全量测试仍为 2227 项通过、2 项跳过、3 项基线失败。
- 本机屏幕录制权限关闭，通过系统辅助功能树和实际 Electron 窗口验证。

## 顶部留白调整

- macOS Electron 实测标题栏由 56 px 降至 48 px，「新聊天」按钮顶部从 y=72 移至 y=56。会话栏展开时，完整 Threadkeep 字标位于系统窗口控件与会话开关之间。收起时，左侧图标栏恢复 `TK` 字标。
- 会话栏开关的收起、展开和焦点保持均通过实测。应用布局、导航和窄屏共 95 项测试通过，前端生产构建、改动文件的 ESLint 和 `git diff --check` 通过。

## Next

退出并重新启动 Electron 主进程后，macOS 原生标题栏生效。已经使用原生标题栏的窗口可刷新前端以加载较紧凑的布局。
