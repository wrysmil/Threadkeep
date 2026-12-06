---
artifact: decision-record
route: api-and-interface-design
skills:
  - source-driven-development
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
source:
  - specs/2026-12-06-threadkeep-rename-spec.md
  - decisions/2026-12-06-threadkeep-brand-rename-decision.md
  - contracts/2026-10-19-contract-zhixu-rename-mapping.md（旧契约，已作废）
created_at: 2026-12-06
status: approved
approved: true
---

# 契约：Threadkeep 标识符映射表

> 本表是本次全量改名的**唯一真相源**。替换脚本按 §3 顺序执行；执行后按 §6 逐条审计残留。
> 旧契约 `2026-10-19-contract-zhixu-rename-mapping.md` 目标为 zhixu，**作废**；本表沿用其大小写敏感原则与上游保护思路。

## 1. 命名规则

| 类别 | 规则 | 示例 |
| --- | --- | --- |
| Python 包 / 模块 | 全小写 | `nanobot` → `threadkeep` |
| Python 类名 | CapWords | `Nanobot` → `Threadkeep` |
| 前端 Hook / 组件 | `use` + CapWords | `useZhixuStream` → `useThreadkeepStream` |
| 环境变量 | 大写下划线 | `NANOBOT_TUI_BIN` → `THREADKEEP_TUI_BIN` |
| npm 私有包 | 小写连字符 | `zhixu-webui` → `threadkeep-webui` |
| npm scope | `@小写/tui` | `@zhixu/tui` → `@threadkeep/tui` |
| HTTP 头 | `X-Word-Word` | `X-Zhixu-Auth` → `X-Threadkeep-Auth` |
| localStorage key | 小写点分 / 连字符 | `zhixu-webui.theme` → `threadkeep-webui.theme` |
| 数据目录 | 点开头小写 | `~/.nanobot` → `~/.threadkeep` |
| 中文品牌 | 英文名直接替换 | 「知序」 → `Threadkeep` |

**大小写敏感**：仓内 `nanobot` 10994、`Nanobot` 145、`NANOBOT` 292、`NanoBot` 2；`zhixu` 550、`Zhixu` 1198、`ZHIXU` 7；「知序」993。**禁止** `sed -i 's/nanobot/threadkeep/g'` 一把梭。

## 2. 主映射表

### 2.1 产品标识

| 旧 | 新 | 位置 | 兼容 |
| --- | --- | --- | --- |
| 包目录 `nanobot/` | `threadkeep/` | 仓库根 | 无 |
| `nanobot/nanobot.py` | `threadkeep/threadkeep.py` | | 无 |
| `from nanobot…` / `import nanobot…` | `from threadkeep…` / `import threadkeep…` | 全仓 | 无 |
| `class Nanobot` | `class Threadkeep` | `nanobot/nanobot.py:68`、`__init__.py` `_LAZY_EXPORTS` | 无 |
| CLI 命令 `nanobot` | `threadkeep`（**保留 `nanobot` alias**） | `pyproject.toml` `[project.scripts]` | alias 保留 ≥1 大版本 |
| `nanobot agent` | `threadkeep agent` | `cli/entry.py` | alias 保留 |

### 2.2 Python 标识符

| 旧 | 新 |
| --- | --- |
| `_set_nanobot_logs` | `_set_threadkeep_logs` |
| `_nanobot_metadata()` / `_parse_nanobot_metadata()` | `_threadkeep_metadata()` / `_parse_threadkeep_metadata()` |
| `_isolate_nanobot_log_activation` | `_isolate_threadkeep_log_activation` |
| `_nanobot_webui_mutation_payload/_request/_caller_chats` | `_threadkeep_webui_*` |
| `_nanobot_trusted_proxy_authenticated` | `_threadkeep_trusted_proxy_authenticated` |
| `_nanobot_model_preset` / `_nanobot_reasoning_effort`（SQLite metadata key） | `_threadkeep_model_preset` / `_threadkeep_reasoning_effort`（**旧键惰性回退**） |
| `nanobot_workspace_scope` | `threadkeep_workspace_scope`（**旧键惰性回退**） |
| `nanobot_llm_usage_source` | `threadkeep_llm_usage_source`（**旧键惰性回退**） |
| `logger.enable("nanobot")` | `logger.enable("threadkeep")` |
| `pkg_files("nanobot")` | `pkg_files("threadkeep")` |
| `f"nanobot-{role}"`（进程标题） | `f"threadkeep-{role}"` |
| `nanobot.agent.tools.*`（`_lazy_default` 字符串路径） | `threadkeep.agent.tools.*` |
| `nanobot/evaluation/memory/zhixu_adapter.py` | `threadkeep/evaluation/memory/threadkeep_adapter.py` |
| `nanobot/webui/zhixu_features_api.py` | `threadkeep/webui/threadkeep_features_api.py` |
| `zhixu_features_action/_payload` | `threadkeep_features_action/_payload` |
| `mode: Literal["zhixu", …]` | `Literal["threadkeep", …]`（**输入容忍旧值 `zhixu`**） |

### 2.3 前端标识符

| 旧 | 新 |
| --- | --- |
| `webui/src/lib/zhixu-client.ts` | `webui/src/lib/threadkeep-client.ts` |
| `ZhixuClient` / `ZhixuClientOptions` | `ThreadkeepClient` / `ThreadkeepClientOptions` |
| `webui/src/hooks/useZhixuStream.ts` | `webui/src/hooks/useThreadkeepStream.ts` |
| `useZhixuStream` | `useThreadkeepStream` |
| `ZhixuTui` | `ThreadkeepTui` |
| `ZhixuFeatureInfo` / `ZhixuFeaturesPayload` / `fetchZhixuFeatures` / `enableZhixuFeature` / `disableZhixuFeature` | `Threadkeep…` |
| `handleZhixuFeatureAction` / `zhixuFeatures*`（props、state） | `handleThreadkeepFeatureAction` / `threadkeepFeatures*` |
| `zhixu-features` / `zhixu-features/enable` / `zhixu-features/disable`（HTTP 路由） | `threadkeep-features` / `…/enable` / `…/disable`（前后端同仓同步改，不兼容） |
| `ZHIXU_LIGHT` / `ZHIXU_DARK` | `THREADKEEP_LIGHT` / `THREADKEEP_DARK` |
| 外观预设 id `zhixu` | `threadkeep`（**旧值归一**：v1→`prism`，v2→`threadkeep`） |
| npm `zhixu-webui` / `@zhixu/tui` / `zhixu-desktop` | `threadkeep-webui` / `@threadkeep/tui` / `threadkeep-desktop` |
| Vite 插件 `zhixu-guard-webui-entry-chunk` / `zhixu-gzip-webui-assets` | `threadkeep-*` |
| Vite HMR 路径 `/__zhixu_vite_hmr` | `/__threadkeep_vite_hmr` |
| 品牌资源 `zhixu-*` / `zhixu_*` | `threadkeep-*` / `threadkeep_*` |
| 插画 `illustrations/zhixu-*.webp` | `illustrations/threadkeep-*.webp` |
| i18n 键 `appearance.zhixu` / `mode.zhixu` | `appearance.threadkeep` / `mode.threadkeep` |

### 2.4 前端持久化标识符（**需兼容**）

| 旧 | 新 | 兼容 |
| --- | --- | --- |
| `zhixu-webui.*` | `threadkeep-webui.*` | `index.html` 一次性前缀迁移 |
| `zhixu.locale` | `threadkeep.locale` | 同上 |
| `zhixu.dock.browser.*` / `zhixu.identity.*` / `zhixu.creative.*` | `threadkeep.*` | 同上（通用前缀迁移覆盖） |
| `nanobot-webui.*` / `nanobot.*` | `threadkeep-*` / `threadkeep.*` | 同上（两代旧名一起迁） |
| `nanobot-static-`（SW 缓存前缀） | `threadkeep-static-` | 无（旧缓存自然过期） |

### 2.5 协议标识符（**需兼容**）

| 旧 | 新 | 兼容 |
| --- | --- | --- |
| `X-Zhixu-Auth` / `x-zhixu-auth` | `X-Threadkeep-Auth` / `x-threadkeep-auth` | 服务端**三读**：Threadkeep → Zhixu → Nanobot |
| `X-Nanobot-Auth` / `x-nanobot-auth` | — | 保留旧名读取（不再作为首选） |
| WS payload `zhixu_features` | `threadkeep_features` | 前后端同仓同步改 |
| `/api/settings/zhixu-features*` | `/api/settings/threadkeep-features*` | 同仓同步改 |

### 2.6 磁盘 / 数据库标识符（**需兼容**）

| 旧 | 新 | 兼容 |
| --- | --- | --- |
| `~/.nanobot`（数据目录根） | `~/.threadkeep` | 新目录优先；旧目录存在时**只读回退**并告警；提供显式迁移命令，不自动搬数据 |
| `~/.nanobot/workspace` | `~/.threadkeep/workspace` | 走同一 `resolve_data_root()` |
| `~/.nanobot/history/cli_history` | `~/.threadkeep/history/cli_history` | 同上 |
| `~/.nanobot/sessions` | `~/.threadkeep/sessions` | 同上 |
| `~/.nanobot/whatsapp-auth` | `~/.threadkeep/whatsapp-auth` | 文档更新 |

### 2.7 环境变量（**需兼容**）

统一前缀 `NANOBOT_` → `THREADKEEP_`（约 60 个变量）。仓内无中心访问器，故：

- **读取点**只改字符串字面量（`os.environ.get("NANOBOT_X")` → `os.environ.get("THREADKEEP_X")`）。
- **启动期归一**：`threadkeep/utils/legacy_env.py::normalize_legacy_env()` 扫描 `os.environ`，凡 `NANOBOT_*` 且未设对应 `THREADKEEP_*` 者复制到新名，并打一次 deprecation warning。在 4 个入口调用：`cli/entry.py:main`、`threadkeep.py::Threadkeep.__init__`、`api/server.py::create_app`、`gateway/runtime.py`。
- `_NANOBOT_COMPLETE`（typer 约定名）**不改**；新增读 `_THREADKEEP_COMPLETE`。
- 构建期（`hatch_build.py`、`webui/build.py`、`Dockerfile` build-arg）**必须保留旧名接受**，这是唯一需要 per-site fallback 的例外。

### 2.8 品牌与文案

| 旧 | 新 |
| --- | --- |
| 「知序」 | `Threadkeep` |
| 「Zhixu」 | `Threadkeep` |
| `zhixu`（品牌上下文） | `threadkeep` |
| README 标题「知序 Zhixu」 | 「Threadkeep」 |
| `bot_name` 默认值 `"nanobot"` | `"Threadkeep"` |
| Feishu 实例默认名 `"nanobot"` | `"Threadkeep"` |
| `api/server.py` `model_name` / `owned_by` 默认 `"zhixu"` | `"threadkeep"` |
| Langfuse salt / tag `"zhixu"` | `"threadkeep"` |
| `docs/guides/deploy-zhixu-gateway.md` | `docs/guides/deploy-threadkeep-gateway.md` |
| `images/zhixu_*`、`images/readme/zhixu-*` | `images/threadkeep_*`、`images/readme/threadkeep-*` |

## 3. 替换执行顺序（严格）

1. 保护哨兵：把 §4 的「不改」字面量替换成不可见占位符。
2. `NANOBOT_` → `THREADKEEP_`（`_NANOBOT_COMPLETE` 已保护）
3. `NanoBot` → `Threadkeep`
4. `Nanobot` → `Threadkeep`
5. `nanobot` → `threadkeep`
6. `ZHIXU` → `THREADKEEP`
7. `Zhixu` → `Threadkeep`
8. `zhixu` → `threadkeep`
9. 「知序」 → `Threadkeep`
10. 恢复哨兵。
11. `git mv` 目录与文件（§2.1 / §2.3 / §2.8 的路径改名）。
12. 手工修补 §5 的 9 个特殊文件。

## 4. 不改清单（哨兵保护）

| 类别 | 具体字面量 | 理由 |
| --- | --- | --- |
| 上游仓库 / 文档 | `HKUDS/nanobot`、`github.com/HKUDS/nanobot`、`raw.githubusercontent.com/HKUDS/nanobot`、`nanobot.wiki` | 指向真实上游，误改即 404 |
| 上游 CLI-Anything | `HKUDS/CLI-Anything`、`hkuds.github.io` | 第三方注册表 |
| PyPI 发行名 | `nanobot-ai` | 上游发布物；`threadkeep-ai` 在 PyPI 不存在（404），改名会让版本检查 / 可选依赖安装同时失效 |
| 上游贡献者署名 | `the nanobot contributors` | 上游署名，改动抹去上游credit |
| 第三方服务自报标识 | `X-OpenRouter-Title: nanobot`、`x-grok-client-identifier: nanobot`、`TOKEN_APP_NAME = "nanobot"`、`DEFAULT_ORIGINATOR = "nanobot"`、`"originator": "nanobot"`、`User-Agent: nanobot (python)`、`"referrer": "nanobot"` | 向外部服务自报客户端身份，改动可能触发对方风控/配额策略，用户零可见收益 |
| 上游法律文本 | `tui/SOURCE_OFFER.md`、`tui/RELINKING.md` 中的 `nanobot` | 上游项目的法律/链接文本 |
| 历史产物 | `.ai-runtime-artifacts/**` | 过程记录，不改写历史 |

## 5. 手工修补清单（替换脚本跑完后逐个改）

| 文件 | 修补内容 |
| --- | --- |
| `threadkeep/config/paths.py` | 新增 `resolve_data_root()`：新目录优先 / 旧目录只读回退 / 告警；把 6 处 `~/.nanobot` 硬编码换成它 |
| `threadkeep/config/loader.py` | `get_config_path()` 走 `resolve_data_root()` |
| `threadkeep/utils/legacy_env.py`（新增） | `normalize_legacy_env()` |
| `threadkeep/cli/entry.py` | 调用 `normalize_legacy_env()`；读 `_THREADKEEP_COMPLETE` 兼容 `_NANOBOT_COMPLETE` |
| `threadkeep/webui/http_utils.py` | 鉴权头三读 |
| `threadkeep/channels/websocket/runtime.py` | bootstrap 校验三读 |
| `webui/index.html` | localStorage **通用前缀迁移**（`zhixu.` / `nanobot.` / `zhixu-webui.` / `nanobot-webui.` → `threadkeep.` / `threadkeep-webui.`） |
| `webui/src/lib/appearance.ts` | 预设 id `zhixu` → `threadkeep`，旧值归一（v1→prism、v2→threadkeep） |
| `threadkeep/evaluation/memory/models.py` + `manifests.py` | `mode` 字段容忍旧值 `zhixu` |
| `pyproject.toml` | `[project.scripts]` 增 `threadkeep`、保留 `nanobot` alias；hatch 打包路径；ruff/basedpyright include |
| `Dockerfile` / `docker-compose.yml` / `.github/workflows/*` / `render*.yaml` | 服务名、build-arg、路径、镜像标签 |

## 6. 验收断言

```bash
# 残留自检：命中必须逐条归入 §4 的七类，或 §5 兼容回退
rg -n -e 'nanobot' -e 'Nanobot' -e 'NANOBOT' -e 'NanoBot' \
   -e 'zhixu' -e 'Zhixu' -e 'ZHIXU' -e '知序' \
   --glob '!.git/**' --glob '!.venv/**' --glob '!**/node_modules/**' \
   --glob '!.ai-runtime-artifacts/**' --glob '!**/dist/**'
```

允许残留的类别：

1. §4 的「不改清单」七类
2. §5 的兼容回退旧名（`X-Nanobot-Auth`、`_NANOBOT_COMPLETE`、`NANOBOT_*` 启动期归一、构建期旧 build-arg、SQLite 旧 key、localStorage 旧前缀、`mode` 旧字面量）
3. 上游致谢（`THIRD_PARTY_NOTICES.md`、`SECURITY.md` 里的上游链接与命令示例中指向 `pip install nanobot-ai` 的上游安装方式）
4. `.ai-runtime-artifacts/` 历史产物

其余任何命中 = 漏改。

## Next

- 执行替换 → 产出 `verifications/2026-12-06-threadkeep-rename-verification-lite.md`
- 需要调整映射 → 直接说修改意见（先改本表，再改代码）
