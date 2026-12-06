---
artifact: verification-lite
route: leader-direct
tier: 1
skills:
  - verification-before-completion
skills_evidence:
  - ~/.agents/skills/verification-before-completion/SKILL.md
source:
  - 采用第 1 款藏果松鼠，并替换桌面版图标
created_at: 2026-12-06
---

# 藏果松鼠桌面图标验证

启动页、主窗口、macOS Dock 和 Electron 打包配置使用同一张 1024 × 1024 透明 PNG。

| 检查 | 结果 |
| --- | --- |
| `npm run test:browser-policy` | 4 项通过 |
| `node --check main.cjs`、`git diff --check -- desktop` | 通过 |
| `electron-builder --mac dir --arm64` | 本地打包成功，产物声明并包含 1024 × 1024 的 `icon.icns` |
| 包内图标渲染 | 已检查 128 × 128 预览，显示藏果松鼠 |
| 打包应用冒烟 | 清除继承的 `ELECTRON_RUN_AS_NODE`，使用隔离数据目录启动，约 2 秒后正常退出 |

Windows 安装包未实打。已有桌面进程继续运行，重启后加载新图标。
