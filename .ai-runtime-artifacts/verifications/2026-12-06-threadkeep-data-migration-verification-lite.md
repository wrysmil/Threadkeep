---
artifact: verification-lite
route: leader-direct
tier: 2
skills: [verification-before-completion]
skills_evidence: [.claude/skills/verification-before-completion/SKILL.md]
created_at: 2026-12-06
status: verified
---

# 验证：Threadkeep 数据目录迁移（`~/.nanobot` → `~/.threadkeep`）

## 背景

品牌改名（nanobot/zhixu → threadkeep）已完成仓库代码层改名，但**运行时数据目录**未迁移：
`~/.threadkeep/config.json` 是网关新生成的**无凭据默认配置**，用户真实凭证、模型预设、
历史会话、记忆库、知识库仍留在 `~/.nanobot`（24MB）。表现为 `threadkeep status` 报
`✗ No provider is configured for model 'anthropic/claude-opus-4-5'`、
`Evaluation API skipped: WebUI bootstrap secret is empty`。

## 迁移策略

- **配置**：新配置为基底（保留新 schema 字段 `knowledge.chunking/embedding/retrieval`、
  `trajectory`、`agents.defaults.consolidate/memoryLogging`），叠加旧配置的用户资产。
- **数据**：rsync **复制而非移动**，`~/.nanobot` 整体保留作回滚。
- **路径改写**：`sessions/*/.workspace`、`plugin-data/*/*/enabled` 的 `root`、
  `MEMORY.md` 的 `zhixu:` → `threadkeep:` 标记前缀。

## 配置搬入清单（实测输出）

| 项 | 值 |
| --- | --- |
| `providers.anthropic` | `apiBase` + `extraHeaders` |
| `providers.openai` | `apiBase` |
| `providers.deepseek` | `apiKey` + `apiBase` + `extraBody` |
| `providers.minimax` | `apiKey` + `apiBase` |
| `providers.custom-provider` | 新增（含 apiKey） |
| `providers.custom-minmax` | 新增（含 apiKey） |
| `providers.custom-volcano-engine-agent-plan` | 新增（含 apiKey） |
| `modelPresets` | `deepseek-flash`、`MiniMax-M3.1-Flash` |
| `agents.defaults` | `modelPreset` / `reasoningEffort` / `memoryEnabled` / `botIcon` / `model` |
| `channels.websocket.tokenIssueSecret` | 43 字符 |
| `evaluation.passphrase` | 已搬入 |
| `tools.mcpServers.playwright` | cwd 改写为 `~/.threadkeep/mcp/playwright` |
| `knowledge.graph` | `uri` / `password` / `extraction.{model,baseUrl,apiKey,thinking,maxTokens,concurrency}` |

**刻意保留新值**（属 schema 默认值演进，非用户显式设置）：`idleCompactAfterMinutes`(15)、
`maxConcurrentSubagents`(4)、`sendToolHints`(true)、`timezone`(Asia/Shanghai/auto)、
`botName`(Threadkeep)。**刻意保留旧值**（用户显式设置）：`memoryEnabled`(true)、
`webuiAllowRemotePackageInstall`(true)、`botIcon`(🐈)。

**跳过**：12 个渠道块（旧配置中全部 `enabled=false` 且无凭据，均为默认值）。

## 数据搬运结果（实测）

| 数据 | 旧目录 | 新目录（迁移后） |
| --- | --- | --- |
| `sessions/` | 35 | **36**（含迁移期间新建 1 个） |
| `webui/` 显示线程 | 67 | **67** |
| `workspace-registry/` | 1058 | **1058** |
| `workspace/memory/state.db` memories | 34 | **34** |
| `workspace/memory/state.db` episodes | 16 | **16** |
| `knowledge/state.db` documents | 5 | **5** |
| `workspace/.git` | 4 commits | **4 + 1 迁移提交**（dream 历史保留） |
| 工作区用户目录 | `PZ-INC-027` `TOOLS.md` `agents` `plugins` `projects` `sessions` `memory-backup-*` `subagent_test.txt` | 已搬入 |
| `identity/active_persona` | 有 | 已搬入 |
| 其他 | `llm_usage.sqlite3` `feedback.jsonl` `history/cli_history` `plugin-data` `cli-apps` `mcp` `cron` `media` `evaluation/runs` | 已搬入 |

## 验证命令与输出

```
$ .venv/bin/threadkeep status
Config: /Users/mima0000/.threadkeep/config.json ✓
Workspace: /Users/mima0000/.threadkeep/workspace ✓
Model: MiniMax-M3.1-Flash (preset: MiniMax-M3.1-Flash)
Agent: ✓ provider/model configuration is ready
```

```
$ curl http://127.0.0.1:18790/health
{"status": "ok", "process": "alive", "ready": true, "websocket": "running"}

$ curl -o /dev/null -w "%{http_code}" http://127.0.0.1:8765/
200
```

鉴权链路（bootstrap 签发 → 令牌访问历史会话）：

```
$ curl -H "X-Threadkeep-Auth: <secret>" http://127.0.0.1:8765/webui/bootstrap
{"token": "nbwt_…", "ws_path": "/", "ws_url": "ws://127.0.0.1:8765/", "expires_in": 300, …}

$ curl -H "Authorization: Bearer <api_token>" http://127.0.0.1:8765/api/sessions
{"sessions": [{"key": "websocket:db18f8e3-…", "created_at": "2026-12-03T00:24:44.615000",
  "workspace_scope": {"project_path": "/Users/mima0000/.threadkeep/workspace", …}}]}
```

真实模型调用（`make_provider` → `chat`）：

```
$ .venv/bin/python -c "…make_provider(cfg).chat([{'role':'user','content':'只回复两个字：正常'}], max_tokens=64)"
preset: MiniMax-M3.1-Flash
reply: '正常'
```

WebUI 构建：`npm --prefix webui run build` → `✓ built in 7.08s`，输出 `threadkeep/web/dist`。

## 已知未闭合项

1. **`~/.nanobot` 未删除**（24MB）——保留作回滚。用户确认后可自行删除。
2. **`threadkeep agent` CLI 崩溃**：`UnicodeDecodeError: 'utf-8' codec can't decode bytes`
   （`setproctitle` 在 Python 3.14 下读取进程标题失败，`threadkeep/cli/process_identity.py:17`）。
   与本次迁移无关，改名前即存在；`threadkeep gateway` 与 `threadkeep status` 均正常。
3. **TUI / Docker 未验证**（本机无 Bun / 未执行 `docker build`）。
4. **残留旧路径引用**：历史会话 transcript（`.jsonl`）内嵌的旧绝对路径属对话记录正文，
   非运行时状态，未改写；`plugin-data` 的 `root`（运行时状态）已改写。

## Next

- 用户确认后清理 `~/.nanobot`（可选）。
- `nanobot` 残留标识符清理决策见对话中的四类清单（发行名 / CLI 别名 / 第三方自报身份 / 上游归属）。
