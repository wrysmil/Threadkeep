---
artifact: review
route: code-review
skills: [requesting-code-review, code-review-and-quality]
skills_evidence:
  - .claude/skills/requesting-code-review/SKILL.md
  - .claude/skills/code-review-and-quality/SKILL.md
range: f70ee8a4 + e5bc2b94（辅助 6aa2a6e6、092c0b82）
branch: desktop-app-v2
reviewed_at: 2026-12-03
reviewer: Leader（自审；独立 reviewer 未派发，见「审查方式与局限」）
status: reviewed-with-fixes
verdict: BLOCK（1×P1 回归失败 + 1×P1 语义错配 + 1×P2 数据丢失风险）
---

# 语义记忆改动代码审查（f70ee8a4 / e5bc2b94）

## 1. 审查范围

| 提交 | 内容 | 规模 |
| --- | --- | --- |
| `f70ee8a4` feat(memory): 让长期记忆可按工作区检索和管理 | 新增 `semantic_graph.py` / `semantic_recall.py`、`memory_search.py` / `memory_graph.py` 工具组、WebUI `/semantic/*` 路由、`memory_presentation.py`，下线工作记忆注入 | 40+ 文件 |
| `e5bc2b94` feat(memory): 记忆空间工具与运行时记忆分工，并改用复核式留存衰减 | `decay.py` +228 行（复核期 / huber 留存 / 复核式归档）、`extractor.py` 收敛到 semantic 轨、工作记忆通道整体删除 | 30+ 文件 |
| `6aa2a6e6` / `092c0b82` | 记忆页下拉样式统一、浏览器验证证据（只读核对） | — |

## 2. 结论速览

| ID | 级别 | 问题 | 位置 |
| --- | --- | --- | --- |
| C1 | 🔴 P1 | 抽取器 `user_id` 写死 `"default"`，与 `ScratchpadWriter.user_id_for_key` 不同源，3 个既有回归测试失败 | `nanobot/agent/loop.py:925-933` |
| C2 | 🔴 P1 | 「复核」语义被短路：到期 + huber 归零 ⇒ 100% 归档；`review_due` / `mark_reviewed` / `last_reviewed_at` 全是死路径 | `nanobot/memory/decay.py:146-226`, `569-636` |
| M1 | 🟠 P2 | 召回即续命：`record_access=True` 时 `touch_memories` 只刷 `last_accessed_at`，不刷 `review_after` ⇒ 被读的记忆永远不「到期复核」，没被读的到期即删 | `nanobot/memory/repository.py:294-313`, `nanobot/memory/semantic_recall.py:86-89` |
| M2 | 🟠 P2 | `memory_space_review` 工具无工作区/可见性校验，可复核任意工作区的记忆；且对「到期但未归档」的条目实际无效 | `nanobot/agent/tools/memory_graph.py:143-183` |
| M3 | 🟠 P2 | `basic` 模式全表载入 + `type` 双重过滤 + 伪造 `relevance=1/(i+1)`，与 keyword/smart 不可比，Agent 会当相似度用 | `nanobot/memory/semantic_recall.py:63-83` |
| M4 | 🟠 P2 | 管理页忘记（走 WS `delete_memory`）不刷新 MEMORY.md 派生稿，注销后的记忆仍被注入上下文 | `webui/.../SemanticMemoryView.tsx:539-550` |
| M5 | 🟠 P2 | 无会话上下文时召回回落 `("default",)`，项目内召回可能漏掉全局记忆（`workspace_scope` 全局子集语义未确认） | `nanobot/agent/tools/memory_search.py:98-104`, `memory_graph.py:25-34` |
| m1 | 🟡 P3 | episode 轨在运行时不可达却仍保留整套并发调用/解析/持久化代码（extractor 4b 分支） | `nanobot/memory/extractor.py:1532`, `2559-2625` |
| m2 | 🟡 P3 | Agent 召回不返回 `created_at/更新`，模型无法判断新鲜度；`importance_score` 由 LLM 自评、无类型下限，0.9 豁免线几乎永久拿不到 | `nanobot/memory/extractor.py:2529-2550` |
| m3 | 🟡 P3 | F401：`nanobot/memory/__init__.py:34` 导出 `SessionEndEvent/SessionEndReason` 未进 `__all__` | ruff |
| m4 | 🟡 P3 | 大量 docstring 描述已下线能力（「写入路径调用」的 `apply_review_schedule` 零调用、「huber 在远端转线性避免断崖」与实际归零矛盾） | `decay.py:30-226` |
| m5 | 🟡 P3 | `basedpyright` 新模块报 `Tool.name/description` 覆盖父类 property（存疑，未单独复现基线） | `memory_admin.py:277/278/466/467` |

## 3. 详细证据

### C1 抽取器 user_id 与 ScratchpadWriter 不同源（P1，回归失败）
`e5bc2b94` 把 `user_id` 从 `ScratchpadWriter.user_id_for_key(session_key)` 改成字面量 `"default"`，但**保留**了「必须与 ScratchpadWriter 写入时同源」的注释：

```python
# nanobot/agent/loop.py:925-933
def _build_extractor(runtime: LLMRuntime, session_key: str) -> MemoryExtractor:
    # ``user_id`` 必须与 ``ScratchpadWriter`` 写入时同源（从 session_key
    # 派生），否则读取的是另一行，工作记忆快照恒为空。
    return MemoryExtractor(services.database, runtime, workspace_id=services.workspace_id, user_id="default")
```

实测：`uv run --no-sync pytest tests/memory tests/webui --ignore=tests/memory/retrieval -q`
→ `7 failed, 2186 passed, 3 skipped`，其中 3 个直接由本改动引入：

```
FAILED tests/memory/test_loop_wiring.py::test_hook_extractor_user_id_derived_from_session_key
FAILED tests/memory/test_loop_wiring.py::test_deletion_extractor_user_id_derived_from_session_key
FAILED tests/memory/test_loop_wiring.py::test_quick_facts_hook_extractor_user_id_derived_from_session_key
E   assert 'default' == '12345'   # tests/memory/test_loop_wiring.py:321
```

另外 4 例与本次无关的环境/既有问题：`tests/memory/vector/test_store_state_machine.py` 2 例（本机全部通过，疑似 flaky）、`tests/webui/test_gateway_webui_smoke.py`（msys `printf.exe` 在沙箱里 `0xC0000022`，跑 `shell-ok` 失败）、`tests/webui/test_session_list_index.py::...preview_budget`（`assert '' == 'visible preview'`，非语义记忆链路）。

**修复建议**：恢复 `user_id=ScratchpadWriter.user_id_for_key(session_key)`；若确实要全库合并到 `"default"`，需同步删掉注释、改掉 3 条测试并说明多用户隔离取消的理由（当前 `memory_space_review` / `delete` 都按 `workspace_id` 而非 `user_id` 隔离，跨用户合并会放大 M2）。

### C2 「复核式留存」实际是「到期即归档」（P1，语义错配）
`decay.py` 的头部契约写「到期只是『待复核』，不是失效」，但归档判定是：

```python
# nanobot/memory/decay.py:621-631
due = review_due(memory, now=now_dt)
if due: stats.review_due += 1
# 到期只是待复核；只有到期且留存跌破阈值才归档。
if due and effective < archive_threshold:   # DECAY_ARCHIVE_THRESHOLD = 0.15
    ...
    _archive_row(conn, memory, now=now)
```

而 huber 曲线在 `tail_end = 2×half_life` 归零，`HALF_LIFE_DAYS == REVIEW_PERIODS_DAYS`：

```python
DECAY_ARCHIVE_THRESHOLD = 0.15
_HUBER_DELTA = 0.5
_HUBER_TAIL_END = 2.0
HALF_LIFE_DAYS: dict[MemoryType, int] = dict(REVIEW_PERIODS_DAYS)  # FACT/EXPERIENCE/SKILL=180, ERROR/PREF=365/90
```

实测 `retention_huber`（任意 importance 都乘同一个留存率）：

| 类型 | days=1×周期 | 1.5× | 留存跌破 0.15 |
| --- | --- | --- | --- |
| FACT / EXPERIENCE / SKILL | 0.471 | 0.236 | **第 302.7 天** |
| ERROR | 0.471 | 0.236 | 第 613.9 天 |
| PREFERENCE | 0.471 | 0.236 | 第 151.4 天 |

所有类型都在第 2 个复核期之前归零 ⇒ 到期后 120 天内必定归档（无论 importance 0.5 还是 0.8）。

真实盘账复现（temp DB，`run_consolidation_for_all_workspaces(dry_run=False)`，`last_accessed_at` 为空）：

```
RUN default ConsolidationStats(processed=2, merged=0, decayed=2, review_due=2, archived=1)
ACTIVE ['m0', 'm4']          # 另一条 created_at 181 天、
RAW m4 ('m4', None, expires_at='...T05:13:18', metadata='{"decay_archived": {"importance_score": 0.5, "effective_importance": 0.0, "days_since_last_access": 543.0}}')
```

连带的死路径：
- `apply_review_schedule`（`decay.py:163`）**全仓零调用**（`grep apply_review_schedule` 仅定义处），「写入即排复核期」只在 `repository.add_memory:83-86` 通过 `schedule_review` 实现，而 `update_memory:342-391` 改内容时不重排 `review_after` ⇒ 编辑过的记忆仍按旧 created_at 到期。
- `review_after` 到期后**不会**有「复核通过 → 续命」的路径：到期条目要么被归档，要么（M1）被 `touch_memories` 的 `last_accessed_at` 推迟。`review_due` 只是一个计数数字。

**修复建议（二选一）**：
1. 「复核」真正生效：到期时若 `importance_score >= 某阈值` 或近期被访问，调 `mark_reviewed` 续排下一周期，仅低价值条目进 huber 衰减归档；
2. 若产品上就接受「无偏好/规则的一律两年内清空」，把 `HALF_LIFE_DAYS` 与 `REVIEW_PERIODS_DAYS` 解耦（例如老记忆 tail_end 只归零到 `archive_threshold` 而非 0），并把 `review_due` 字段、`mark_reviewed`、`memory_space_review` 工具、文档里的「复核」表述一起下线，避免运维误以为有复核环节。

### M1 召回即续命的副作用
```python
# nanobot/memory/repository.py:306-312
conn.execute("UPDATE memories SET last_accessed_at = ?, access_count = access_count + 1 WHERE id = ?", (now, memory_id))
```
`recall_semantic(..., record_access=True)`（Agent 侧）只刷 `last_accessed_at`。结果：被召回 1 次的 FACT 从「最后一次访问」重新计时，永远不会排队复核；一个热点查询还能把库里的整批老事实反复续命。冷门但正确的知识才是复核要保护的对象，当前实现恰好把保护和热度绑定。

### M2 `memory_space_review` 越界 + 无效
```python
# nanobot/agent/tools/memory_graph.py:178-180
with database.connect() as conn:
    if not mark_reviewed(conn, memory_id):
        return ToolResult.error("找不到该记忆")
```
无 `workspace_ids` 过滤（同文件其它工具都走 `_visibility_provider`），可对任意 `id` 复核；同时因 C2，到期未归档的条目复核后又会在下一周期到期被归档（`mark_reviewed` 不再受保护），工具语义对用户不可预测。

### M3 basic 模式
```python
# nanobot/memory/semantic_recall.py:63-83
memories = [m for m in repository.list_memories(conn, workspace_ids=..., type=type_value,
            order_by="importance", include_inactive=False) if text.casefold() in m.content.casefold()][:fetch_limit]
candidates = [(memory, 1.0 / (index + 1)) for index, memory in enumerate(memories)]
```
- 全表载入后在 Python 过滤，大库 O(N)；
- `list_memories` 已按 `type` 过滤，`run_semantic` 循环里又 `if memory.type != type_value: continue` 二次过滤；
- `relevance` 是序号倒数，和 `smart` 的余弦相似度同名字段返回给 Agent（`memory_search.py:119`）。建议 `basic` 返回 `relevance=None` 或标记 `score_kind`。

### M4 忘记不刷新派生稿
`webui/src/components/settings/memory/SemanticMemoryView.tsx:539-550` → `deleteMemory(client, memory.id)`（WS mutation），不再调用 `refresh_derived`；MEMORY.md / USER.md 里仍残留被忘记的内容，下次上下文注入还在。同类问题在运行时记忆页应一致处理。

### M5 无会话上下文回落全局
```python
# nanobot/agent/tools/memory_search.py:98-104
workspace_ids = (tuple(provider(session_key)) if provider and session_key else ("default",))
```
`memory_graph.py:25-34` 同一模式。若某个工具在子 Agent / 后台任务里没有 `session_key`，项目内会话召回不到全局记忆。需确认 `workspace_scope` 是否包含全局子集；否则应回落到 `memory_visibility_ids(workspace)`。

## 4. 做得对的部分

- 「智能 / 关键词 / 基础」三模式统一进 `recall_semantic`，Agent 与管理页共用同一实现（`semantic_recall.py`），WebUI 只读走 HTTP、写走 WS mutation 白名单，边界干净。
- `recall_semantic` 在 `basic` 下刻意不走 FTS 的中文四字回退与查询解析器，注释写明了意图。
- `touch_memories` 只在新召回路径上打点、管理页检索 `record_access=False`，避免「看一眼就续命」。
- 工具自动发现（`nanobot/agent/tools/loader.py:43-66` 按类名排序 pkgutil 扫描）保证 5 个 `memory_space_*` 工具无注册遗漏，`test_loop_wiring` 的注册表断言是真正的护栏。
- 抽取收敛到 semantic 单轨（`tracks=["semantic"]`），失败以 `failed_tracks` 结构化上报，不再伪装成空成功。
- 前端 `RecallView` / `EntitiesView` 都做了竞态保护（`current` 标志 / `requestId` 自增），`SemanticMemoryView.tsx` 无 useEffect 泄漏。
- 全量相关测试：`tests/memory/test_semantic_recall.py`、`test_semantic_runtime_decommission.py`、`test_semantic_graph.py`、`test_decay.py`、`tests/agent/test_semantic_memory_tools.py`、`tests/webui/test_semantic_memory_routes.py`、`test_semantic_memory_api.py` → **49 passed**。

## 5. 审查方式与局限

- 本审查由 Leader 自审完成（用户未要求独立 reviewer 子 Agent）；已逐文件读完整 diff 涉及的后端模块与 `SemanticMemoryView.tsx`。
- 未跑 `webui` 的 `bun run test`（前端样式提交 6aa2a6e6 未做浏览器复验，仅读了 092c0b82 记录的证据）。
- `basedpyright` 全项目 2818 errors，绝大多数为既有（telegram/matrix/discord 通道），未做基线逐项比对；仅记录可疑新模块条目（m5）。
- 沙箱限制：pwsh 管道重定向不可用、`printf.exe` 无法启动，导致 1 例 gateway smoke 测试被判失败，与代码无关。

## 6. 处置建议

阻塞合并：C1、C2。建议同一 review-fix 轮次内一起修 M1、M2（二者与 C2 的「复核」契约同源），M3/M4/M5 可并行跟进；m1~m5 不阻塞。
