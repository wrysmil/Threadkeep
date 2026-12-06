---
artifact: execution-log
route: harness-kit:leader-direct
skills:
  - source-driven-development
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
created_at: 2026-12-06
---

# Threadkeep 全量改名 — 执行日志

## 执行方式

单写者顺序替换（品牌串跨 1400+ 文件，并行分片必然在共享文件冲突）。
脚本：`.ai-runtime-artifacts/execution-logs/threadkeep-rename-apply.py`（从仓库根执行，因脚本所在
`.ai-runtime-artifacts/` 会被 skip 逻辑排除；已加 `.ai-runtime-artifacts` 顶层跳过）。

## 步骤与结果

| 步骤 | 动作 | 结果 |
| --- | --- | --- |
| 1 | 保护哨兵（§4 不改清单）+ 顺序替换 nanobot/zhixu/知序 | 1665 文件内容变更 |
| 2 | `git mv nanobot threadkeep` | OK |
| 3 | `git mv` 全部 zhixu-*/nanobot* 文件名 → threadkeep | 41 个文件 |
| 4 | 手工修补（paths/loader/legacy_env/entry/server/gateway/sdk/http_utils/skills/skills_api/model_selection/eval models+manifests/index.html/appearance/useTheme/BrandMark/pyproject/hatch_build/build.py/dev.py/desktop main.cjs） | 完成 |
| 5 | ruff --fix（import 排序等） | 60 自动修复 |
| 6 | 重装 editable 包 | `nanobot-ai==0.3.0`，console scripts `threadkeep`+`nanobot` |
| 7 | `threadkeep --version` / `--help` | 正常 |

## 改动规模

- 内容变更 + 重命名：约 1852 个受控路径（其中 910 个为 git mv 重命名）
- 文件名改写：41 个（含品牌图片资源、TS 客户端、Python 适配器）
- 新建：`threadkeep/utils/legacy_env.py`

## 关键兼容修补（均已回读 / 编译 / 测试）

1. 数据目录：`config/paths.py` 新增 `resolve_data_root()`（新目录优先 / 旧目录只读回退 / 迁移函数），`loader.get_config_path()` 走它
2. 环境变量：`utils/legacy_env.py::normalize_legacy_env()`，在 entry / server.create_app / gateway.run / SDK `Threadkeep.__init__` 四处调用
3. 鉴权头：`http_utils.py` 三读 Threadkeep → Zhixu → Nanobot
4. localStorage：`index.html` 前缀映射迁移（nanobot-/zhixu- → threadkeep-，保留点分隔）
5. 外观预设：`appearance.ts` + `index.html` 把旧值 `zhixu` 归一为 `threadkeep`
6. skill metadata：`skills.py` / `skills_api.py` 读取链 threadkeep → zhixu → nanobot → openclaw
7. SQLite metadata key：`model_selection.py` 旧键惰性回退
8. 记忆评估 mode：models.py / manifests.py 字段容忍旧值 `zhixu`
9. 构建期 build-arg：`hatch_build.py` / `webui/build.py` 接受旧 `NANOBOT_*`；`desktop/main.cjs` 接受旧 `NANOBOT_HOME`
10. CLI 补全：接受 `_THREADKEEP_COMPLETE` 与旧 `_NANOBOT_COMPLETE`

## 保护回滚（替换误伤后复原）

- 上游：`HKUDS/nanobot` 全部 URL、`nanobot.wiki`、`nanobot-ai` 发行名、`the nanobot contributors` 署名
- 第三方自报：`X-OpenRouter-Title`、`x-grok-client-identifier`、`TOKEN_APP_NAME`、`DEFAULT_ORIGINATOR`、`originator`、`referrer`、`User-Agent (python)`、`client_name`、`_VOLCENGINE_TRAFFIC_TAG`、GitHub Copilot `USER_AGENT="nanobot/0.1"`
- 构建期旧 build-arg 回退、SQLite/localStorage/mode 旧值回退

## 遗留（需用户决策 / 未验证）

- TUI：本机无 Bun，`tui/` 未跑 `bun run check/test/build`，标注未验证项
- 本地数据目录 `~/.nanobot`（23MB 真实数据）未自动迁移，提供 `resolve_data_root()` 回退 + 迁移函数
- 远端仓库名 `wrysmil/Zhixu → wrysmil/Threadkeep` 与本地目录改名见后续步骤
- PyPI 发行名保持 `nanobot-ai`（`threadkeep-ai` 在 PyPI 不存在，改名会让版本检查/可选依赖安装失效）
