---
artifact: decision-record
route: harness-kit:architecture-decision
skills:
  - source-driven-development
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
source:
  - 用户原话：Threadkeep 更好一些，你现在帮我把项目目录 && Readme 都更新下吧
  - 用户范围确认：全量改名 + 同步改远端仓库名
created_at: 2026-12-06
---

# Threadkeep 品牌改名决策

## 决策

把项目品牌从「知序 Zhixu（上游 nanobot）」整体改为 **Threadkeep**，并一次性完成代码标识符、数据目录、界面文案、文档、部署配置、GitHub 远端仓库名与本地目录名的同步。发布名 `nanobot-ai` 与上游 `HKUDS/nanobot` 的链接保持不变。

## 背景

- 用户先定名「知序 Zhixu」，已落地过一轮半成品改名（界面文案已改、Python 包目录仍是 `nanobot/`），随后改判英文品牌 **Threadkeep**（thread = 对话/任务脉络，keep = 保留）。
- 用户确认范围：**全量改名**（包目录 + CLI + 数据目录 + 11 个语言包文案），并**同步改远端仓库名**。
- 旧契约 `contracts/2026-10-19-contract-zhixu-rename-mapping.md` 的映射目标已作废，但沿用其中两条原则：大小写敏感替换、上游/第三方引用保护清单。

## 接受方案

一次性全量替换 + 有限兼容回退：

- 替换用**单写者顺序脚本**，替换前用哨兵保护清单（上游 URL、PyPI 发行名、第三方服务自报标识、内部无副作用标识），替换后逐条审计残留。
- 兼容面只保留用户真的会遇到的那几条：鉴权头、localStorage 前缀、环境变量、数据目录、skill metadata、SQLite metadata key、记忆评估 mode 字面量。
- 数据目录不做自动搬迁：新目录优先，旧目录只读回退，另给显式迁移命令。

## 拒绝方案

| 方案 | 拒绝原因 |
| --- | --- |
| 只改 README 和目录名 | 用户明确选了全量改名；半成品状态已经造成一次返工 |
| 改名 PyPI 发行名 `nanobot-ai` → `threadkeep-ai` | PyPI 上 `threadkeep-ai` 不存在，`pip install`、可选依赖安装、版本检查三处会同时失效，收益仅是名字好看 |
| 自动把 `~/.nanobot` 搬到 `~/.threadkeep` | 本机该目录有 23MB 真实数据（config / sessions / memory），自动搬迁是不可逆风险 |
| 并行子 Agent 分片替换 | 全局品牌串跨 1400+ 文件，分片必然在共享文件上冲突 |
| 改上游 `HKUDS/nanobot` URL 与 HTTP-Referer | 指向真实上游仓库与第三方服务自报身份，改动会破坏 release 下载与被上游识别的客户端标识 |

## 风险

见 `specs/2026-12-06-threadkeep-rename-spec.md` §5。

## 后续动作

1. 远端仓库改名后旧地址依赖 GitHub 302 重定向，确认 README 链接可用。
2. 本地 `~/.nanobot` → `~/.threadkeep` 由用户在方便时执行迁移命令。
3. TUI 相关改动本机缺 Bun 验证，标注为未验证项。

## Next

- 执行 → 说「执行」
- 调整映射 → 直接说修改意见
