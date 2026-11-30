# 增量 3 执行日志：技能复盘、配对回测、人工采纳与回退、聊天技能条

- 日期：2026-11-30
- 分支：feature/desktop-app
- 对应 spec：`.ai-runtime-artifacts/specs/2026-11-30-memory-evolution-and-spaces-spec.md` §6.2、§7.1、§8
- 用户指令：m01060「继续完成所有增量，完成一个comit然后push一个」

## 交付内容

### 数据层（schema v5 → v6）

`nanobot/memory/database.py`

| 表 | 作用 |
| --- | --- |
| `skill_versions` | 技能正文的不可变版本快照（`UNIQUE(workspace_id, skill_name, version)`） |
| `skill_backtests` | 一次配对回测的结论（基线/候选版本、verdict、摘要） |
| `skill_backtest_cases` | 逐用例得分与通过状态 |

### 技能进化核心（新增 `nanobot/agent/skill_evolution.py`）

- `EvalCheck(text, must)` / `EvalCase(key, prompt, checks)`：用例与检查项，`must` 为必选项。
- `grade_answer(answer, checks)`：必选项权重 2、普通项权重 1；只有全部检查项命中才算 `passed`。
- `capture_version` / `list_versions` / `current_version`：以磁盘 `skills/<name>/SKILL.md` 为准做版本快照。
- `run_paired_backtest`：同一批用例分别跑基线与候选，逐条比较；**任一用例分数下降或基线通过的检查项在候选里失败 → `regressed`**；执行器缺失时结论为 `unmeasured`，不会被误采纳。
- `adopt_skill` / `rollback_skill`：写回 `SKILL.md` 并记一条新版本，`rollback` 本身就是「回退并留痕」。
- `record_skill_suggestion`：技能建议走统一的 `review_suggestions`，`dedupe_key = sha256(skill_name + 内容 sha256)`。

### 建议采纳

`nanobot/memory/reviews.py` 新增 `TARGET_SKILL` 与 `_apply_skill`：采纳技能建议时调用 `adopt_skill` 写回技能正文，返回 `<skill>@v<N>` 作为落地凭据。

### WebUI 接口

- `nanobot/webui/memory_api.py`：`list_skills_payload`、`skill_versions_payload`、`capture_skill_version_payload`、`suggest_skill_payload`、`run_skill_backtest_payload`（候选缺省取该技能最新待审阅建议正文；内容断言执行器 = 技能正文本身）、`adopt_skill_payload`、`rollback_skill_payload`。
- `nanobot/webui/memory_routes.py`：7 个 action（`memory-skills`、`memory-skill-versions|capture|suggest|backtest|adopt|rollback`）+ 可空 callable；`_skill_name` 校验，回退版本必须为正整数。
- `nanobot/webui/settings_routes.py`：7 条路径注册，回测/采纳/回退/建议/快照进 `_MEMORY_MUTATION_PATHS`。
- `nanobot/webui/gateway_services.py`、`nanobot/webui/ws_http.py`：接线与 `memory.skill.*` 动作映射。

### 聊天回合技能条

- `nanobot/webui/transcript.py`：`turn_skill_names(lines)` 扫 `tool_events` 中 `read_file` 且路径以 `/SKILL.md` 结尾的调用，取父目录名；`_attach_turn_skills` 把技能名挂到该回合最后一个非 trace/compaction 的 assistant 消息；线程载荷新增 `turn_skills`。
- `webui/src/components/MessageBubble.tsx`：气泡 footer 渲染 `data-testid="turn-skills"` 的「本回合技能 <names>」，位于状态之后、复制按钮之前。

### 记忆中心前端

- `webui/src/components/settings/memory/SkillsPanel.tsx`：技能下拉、版本记录（快照/回退）、候选正文、回测用例（`*` 前缀为必选）、配对回测结果与回测历史、采纳候选。
- `MemorySection.tsx`：新增「技能进化」页签（`skills`）。
- `webui/src/lib/types.ts`、`webui/src/lib/api.ts`：技能清单/版本/回测类型与 7 个调用。

## 验证

命令与结果（工作区 `/Users/mima0000/Documents/学习-001/rea-项目/Zhixu`）：

```bash
uv run --no-sync pytest tests/memory tests/webui tests/agent/test_skill_evolution.py -q
# 2341 passed, 2 skipped, 1 failed
# 唯一失败 tests/webui/test_session_list_index.py::test_webui_session_list_skips_provider_state_before_preview_budget
# 属既有失败（HEAD 基线同样失败），与本增量无关

uv run --no-sync pytest tests/agent/test_skill_evolution.py tests/webui/test_skill_evolution_api.py tests/webui/test_transcript_feedback.py -q
# 19 passed

cd webui && node node_modules/vitest/vitest.mjs run
# 2189 passed, 2 skipped, 6 failed
# 6 条均为既有失败：knowledge-experience 4 条、thread-composer 1 条、thread-shell 1 条

cd webui && node node_modules/typescript/bin/tsc -p tsconfig.build.json --noEmit
# 仅剩既有 webui/src/lib/remark-tex-math.ts 缺依赖报错

uv run --no-sync ruff check <本增量改动文件>
# All checks passed
```

新增测试：

- `tests/agent/test_skill_evolution.py`（8）：版本递增、缺技能、权重评分、回归阻止、不更差通过、无执行器、采纳+回退往返、建议去重。
- `tests/webui/test_skill_evolution_api.py`（8）：动作登记、清单与快照、回归阻止与历史、候选取自建议、缺用例报错、采纳+回退、技能建议采纳写回、dispatch 路由与参数校验。
- `tests/webui/test_transcript_feedback.py`（+1）：每回合技能名解析（去重、忽略非 SKILL.md 与非 read_file）。
- `webui/src/tests/memory-skills.test.tsx`（4）：用例行解析、清单与版本、回测阻止结论与历史、缺用例报错。
- `webui/src/tests/message-bubble.test.tsx`（+2）：技能条渲染、无技能时不渲染。

## 已知限制

1. 回测执行器是「内容断言」：把技能正文本身当作被测回答，检查项用「必须包含文本」表达。真实的多步工具执行回测尚未接入，需要 agent 运行时注入执行器。
2. 技能复盘目前只落建议（`record_skill_suggestion`），没有自动从会话轨迹生成建议的调度器；自动链路留待增量 4 之后按需接入。
3. 技能条只统计 `read_file` 读取 `SKILL.md` 的行为，通过其他方式加载技能（例如插件注入）不会出现在条上。

## 提交

```
feat(memory): 技能自进化、配对回测与聊天技能条
```
