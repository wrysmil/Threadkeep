---
artifact: spec
route: harness-kit:leader-direct
skills:
  - source-driven-development
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
source:
  - 用户原话：Threadkeep 更好一些，你现在帮我把项目目录 && Readme 都更新下吧
  - 用户范围确认：全量改名 + 同步改远端仓库名
  - contracts/2026-10-19-contract-zhixu-rename-mapping.md（旧契约，已作废）
created_at: 2026-12-06
status: approved
approved: true
---

# Threadkeep 全量改名 Spec

## 1. 目标与范围

把项目品牌从「知序 Zhixu / nanobot」整体切换到 **Threadkeep**，一次到位，不留半成品：

| 层 | 范围 | 状态 |
| --- | --- | --- |
| Python 包 | 目录 `nanobot/` → `threadkeep/`，全仓 import / 字符串路径 | 改 |
| Python 标识符 | `Nanobot` → `Threadkeep`、`_nanobot_*` → `_threadkeep_*` | 改 |
| CLI | 命令 `nanobot` → `threadkeep`（保留 `nanobot` 兼容 alias） | 改 + 兼容 |
| 数据目录 | `~/.nanobot` → `~/.threadkeep`（旧目录只读回退 + 迁移命令） | 改 + 兼容 |
| 环境变量 | `NANOBOT_*` → `THREADKEEP_*`（启动期旧→新归一） | 改 + 兼容 |
| WebUI 前端 | `ZhixuClient` / `useZhixuStream` / `zhixu-features` 路由 / 品牌资源 | 改 |
| WebUI 文案 | 11 个语言包 + `index.html` 里的「知序」 | 改 |
| README / docs | 品牌、链接、命令、路径 | 改 |
| 部署 | Docker compose service 名、GitHub Actions 路径 | 改 |
| 远端仓库 | `wrysmil/Zhixu` → `wrysmil/Threadkeep` | 改 |
| 本地目录 | `…/rea-项目/Zhixu` → `…/rea-项目/Threadkeep` | 改 |

**非目标：** 不改上游 `HKUDS/nanobot` 的 URL 与署名；不改 PyPI 发行名 `nanobot-ai`（见契约 §2 EX-1）；不重构无关代码；不写迁移脚本文件（迁移是运行时行为）。

## 2. 标识符映射（摘要，完整表见契约产物）

- Python 包 / 模块：小写无分隔 → `threadkeep`
- Python 类名：CapWords → `Threadkeep`
- 环境变量：`大写下划线` → `THREADKEEP_*`
- npm 包：小写连字符 → `threadkeep-webui` / `@threadkeep/tui` / `threadkeep-desktop`
- HTTP 头：`X-Threadkeep-Auth`（保留 `X-Zhixu-Auth`、`X-Nanobot-Auth` 读取）
- localStorage：`threadkeep.*` / `threadkeep-webui.*`（旧 `zhixu.*` / `nanobot.*` 前缀一次性迁移）
- 数据目录：`~/.threadkeep`
- 中文品牌：「知序」→「Threadkeep」

## 3. 兼容策略

| 面 | 策略 |
| --- | --- |
| 鉴权头 | 三读：`X-Threadkeep-Auth` → `X-Zhixu-Auth` → `X-Nanobot-Auth` |
| localStorage | `index.html` 一次性前缀迁移：`zhixu.` / `nanobot.` → `threadkeep.` |
| 外观预设 id | 旧值 `zhixu` 归一：schemaVersion 1 → `prism`（沿用旧迁移），2 → `threadkeep` |
| 环境变量 | 进程入口归一旧 → 新，命中打 deprecation warning |
| 数据目录 | 新目录优先；旧目录存在时只读回退并告警，另有显式迁移命令 |
| skill metadata | 读取链 `threadkeep` → `zhixu` → `nanobot` → `openclaw` |
| 记忆评估 mode | 字面量改 `threadkeep`，解析时容忍旧值 `zhixu` |
| SQLite metadata key | 新键写入，旧键惰性回退 |

## 4. 验收

1. `pytest` 全绿（`uv run --no-sync python -m pytest tests/ -q`）
2. `ruff check threadkeep tests conftest.py` 无错
3. `basedpyright` 无新增错误
4. `npm --prefix webui run build` 成功；`npm --prefix webui test` 全绿
5. 残留审计：仓内 `nanobot` / `zhixu` / `知序` 每一处命中都能归入契约 §3 的「不改 / 兼容回退 / 上游署名 / 历史产物」四类
6. README 内所有链接与路径指向新名字

## 5. 风险

| 风险 | 缓解 |
| --- | --- |
| 1400+ 文件机械替换误伤上游引用 | 替换前用哨兵保护清单，替换后逐条审计 |
| 本地 `~/.nanobot` 有 23MB 真实数据 | 新目录优先 + 旧目录只读回退 + 显式迁移命令，不自动搬数据 |
| 可编辑安装的 console script 指向旧模块 | 改完 `pyproject.toml` 后重装 editable 包 |
| TUI 依赖 Bun，本机没有 Bun | 标注为未验证项，不伪称通过 |
| 用户正在运行的桌面端 / 网关进程持有旧路径 | 只改仓库代码，不动运行中的进程；提示用户重启 |

## 6. 执行编排

全局替换是**单写者**作业（一次顺序扫描 + 一次校验扫描），并行 WU 会在同一批文件上冲突 → 不用并行子 Agent；改用：
1. 决策与契约产物（本文 + contracts/）
2. 替换脚本（一次性顺序执行，脚本入 `execution-logs/`）
3. 手工修补 9 个特殊文件（数据目录 / 鉴权头 / localStorage 迁移 / 外观预设 / skill metadata / Docker / entrypoint / pyproject scripts）
4. 验证产物（verification-lite）

## Next

- 执行替换与验证 → 产出 `verifications/2026-12-06-threadkeep-rename-verification-lite.md`
- 需要调整映射 → 直接说修改意见（先改契约再改代码）
