# 记忆审查（Audit）真人交互实测 + 聊天页 `/审查记忆` 功能落盘

- 日期：2026-12-06
- 分支：feature/desktop-app-v2-threadkeep
- 性质：真实交互流程实测（把 AI 当真人操作 / 无数据可 mock 工作区·会话·记忆）＋ 新增功能
- 解释器：`.venv/bin/python`（Python 3.14.3）

## 一、实测范围

| 目标 | 方式 | 结论 |
| --- | --- | --- |
| 真实会话走一次记忆审查（idle review 抽取 + 写回 USER/MEMORY.md） | 真 `MemoryDatabase` + 真 `MemoryReview` + 真 `project_runtime_memory`，仅 mock LLM 与 documents | 通过（见 `mem_review_demo.py`） |
| WebUI 记忆复核 API（`memory-review` / 到期判定 / 恢复） | 真 `MemoryServices`，mock 工作区数据 | 通过（见 `mem_api_demo.py`） |
| opt-out（用户说“别记”）是否真正阻断送审 | 构造两轮会话观察送审 payload | **发现真实缺陷并修复**（见下） |
| 聊天页 `/审查记忆` 命令 | 后端 builtin + 前端命令面板/图标/i18n | 已实现并通过测试/构建 |

## 二、发现并修复的真实缺陷：opt-out 正则盲区

`threadkeep/memory/write_review.py` 中 `_NEGATIVE` 原为：

```
(?:请\s*)?(?:别|不要|不用|不必|不需要|勿|禁止)\s*(?:再|自动)?\s*
```

副词只能出现在否定词**之后**（“别**再**记”），导致口语里最常见的「副詞插在否定词前」的说法漏判：

- `这次先别记到记忆里，我们随便聊聊` → 旧版 `_OPT_OUT.search` = **False**
- `先别记到记忆里` / `这次暂时不要记住` → 旧版 = **False**

后果：`complete_turn` 里 `if not self._enabled() or _OPT_OUT.search(text): state.pending.clear(); return`
不触发，**用户明确说“别记”的这一轮仍被追加进 review pending，并送进审查模型 payload**。

两轮探针（`/tmp/probe4.py`）取证：

- 修复前：`TURNS: [(0, '这次先别记到记忆里，我们'), (1, '以后都用 uv 装依赖，')]`
- 修复后：`TURNS: [(0, '以后都用 uv 装依赖，')]` ✅

修复（允许「你/您 + 先/暂时/暂/还是」出现在否定词前）：

```
_NEGATIVE = r"(?:请\s*)?(?:你|您)?\s*(?:先|暂时|暂|还是)?\s*(?:别|不要|不用|不必|不需要|勿|禁止)\s*(?:再|自动)?\s*"
```

回归保护（`tests/memory/test_write_review.py::test_opt_out_covers_adverb_before_negative`）：
“先别/暂时不要/请你先别” 判为不记；“先别说这么多/我们先跑测试/别先急着改” 不误判。

## 三、WebUI 记忆复核 API 实测结论（`mem_api_demo.py`）

- 到期判定：`review_after` 拨到过去 → `review_due=True`，且仅该条为真。
- 复核重排：`mark_memory_reviewed` 后 `review_after` 排到下一周期（+180 天），写 `last_reviewed_at`，`review_due=False`。
- 404：对不存在 id 复核 → `WebUIMemoryError status=404 memory not found`。
- 恢复：模拟真正归档（`expires_at` 置过去）后 `restore_memory` → `expires_at=None`、`review_after` 重排、`review_due=False`。
- 注意：`restore_archived` 对 `expires_at` 为空的未归档行是幂等空操作（`if not row["expires_at"]: return True`），因此只拨 `review_after` 不拨 `expires_at` 时 restore 不会重排——这是语义正确的（restore 针对归档，不针对复核到期）。

## 四、聊天页 `/审查记忆` 功能

### 后端（`threadkeep/command/builtin.py`）
- 新增 `BuiltinCommandSpec("/审查记忆", ...)`，`icon="clipboard-check"`，`arg_hint="[同意]"`，`accepts_args=True`，`lifecycle=side_channel`。
- 新增 handler `cmd_review_memory(ctx)`：
  - 默认**只读巡检**：统计 总/活跃/已归档/到期待复核，列出待复核条目摘要，并提示 `/审查记忆 同意`。
  - 带参数 `同意|通过|确认|apply|fix|reviewed|--apply` 时：对全部到期待复核条目逐个 `mark_reviewed`，再 `refresh_memory_md` 同步派生文件，回执“已复核 N 条”。
  - `ctx.loop._memory_services_for_tools()` 取 MemoryServices；不可用则回“记忆服务不可用”。
- 注册：`router.exact("/审查记忆", ...)` + `router.prefix("/审查记忆 ", ...)`。
- 生命周期：`builtin_command_starts_agent_turn("/审查记忆")` = False（side_channel），由 `_dispatch_command` 直接回执，不进 LLM。

### 前端
- 命令面板来自后端 `/api/commands`（`builtin_command_palette()` 已自动带出），选中填入输入框，回车发送即执行。
- i18n：新增 `thread.composer.slash.commands.审查记忆.title/.description` 到 zh-CN / zh-TW / en。
- 图标：`webui/src/lib/agents/icons.ts` 原缺 `clipboard-check`，已 import `ClipboardCheck` 并注册到 `LUCIDE_ICONS`。

## 五、验证结果

| 检查 | 结果 |
| --- | --- |
| `pytest tests/command/test_builtin_review_memory.py` | 4 passed |
| `pytest tests/memory/ tests/command/` | 1304 passed |
| `pytest tests/memory/test_write_review.py` | 8 passed（含新增 opt-out 回归） |
| `ruff check`（改动文件） | All checks passed |
| `webui bun run build` | ✓ built（无 TS 错误） |
| opt-out 两轮探针 | 修复后送审仅含非 opt-out 轮 |

## 六、产物
- `.ai-runtime-artifacts/verifications/mem_review_demo.py` — 端到端记忆审查真人演练
- `.ai-runtime-artifacts/verifications/mem_api_demo.py` — WebUI 复核 API 演练
- `tests/command/test_builtin_review_memory.py` — `/审查记忆` 命令测试
- `tests/memory/test_write_review.py` — 追加 opt-out 副词回归用例

## 七、备注 / 风险
- 新增命令 key 为中文 `审查记忆`（i18n key 由 `command.replace(/^\//,"").replace(/-/g,"_")` 得到），非 ASCII 的 i18n key 在该项目是首次使用；已确认前端 `slashCommandI18nKey` 仅替换 `/` 与 `-`，中文原样保留，构造出的 key 与 locale 中一致，构建通过。
- opt-out 修复扩大了一点点匹配面（允许“先”出现在否定词前），已通过正/负样例回归确认不误伤不含记忆动词的“先别/先”。
