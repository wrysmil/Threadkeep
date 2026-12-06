# P4 — engram 对齐改造清单（v2 基线重写版）

> 状态：**需求冻结，待开工**（2026-12-03 重写）
>
> 来源：2026-12-03 与 `Gentleman-Programming/engram`（Go，提交 `11521f4`）的四模块逐项对比。
>
> **本版替代同日早先版本。** 早先版本约三分之一内容基于 `MemoryExtractor` 的批次协议，而该链路在 v2 已不再装配（见 §0）。本版以 `write_review.py` 的真实链路为基线重写，并在附录 B 补上新的防污染机制。
>
> 本文只记录"要改什么、改到哪、怎么验"。涉及算法计算的条目（R1/R4/R5/R6）标注 `算法`，改动前必须先定口径。

## 目标

把对比中确认的缺口收敛成可验收的需求，按性质分四类：

1. **误读成本**：已下线的链路仍留在代码、配置、注释里，每个新读者都要重新踩一遍（R0）。
2. **演进失效**：同一件事换个说法就占新槽位，满了把早期那条挤进冷存储，而不是被更新（R1）。
3. **静默丢失**：8 轮窗口和 20 次封顶都在无声丢弃内容，无日志无计数（R2）。
4. **算分与结构**：`importance` 有一档永久免淘汰、FTS 全列等权、`confidence` 恒 0.5（R4/R5/R6）。

---

## 0. 为什么重写这一版

### 0.1 上一版三条判断失效

| 上一版结论 | 实际情况 | 证据 |
|---|---|---|
| R7「情节轨空跑，每次抽取多一次 LLM 调用」 | 情节轨**已停止发起调用**，`_execute_batch` 实际传的是 `tracks=["semantic"]`；整条批次链路本身也不再被装配 | `extractor.py:1532`、`loop.py:968` |
| 「8000 字符截断后游标照推，中段永不重抽」 | 该截断属于批次链路，v2 不执行；新链路按轮次截 1500 字符，不存在整体截断 | `write_review.py:59-60` |
| 「failed 也算未完成，会挡住该会话后续提取」 | 批次表与游标判定同上，均不在 v2 执行路径上 | `database.py:660` |

### 0.2 失效的根因

上一版读的是 `threadkeep/memory/extractor.py`（批次协议），但 v2 的生产装配里**只有一个钩子工厂**：

```python
# threadkeep/agent/loop.py:968
self._hook_factories.append(_review_hook)
```

`_review_hook` 来自 `write_review.py`。`MemoryExtractionHook` 在非测试代码里只剩自身定义与 `hooks/__init__.py` 的导出，**没有任何装配点**。

`_extractor_provider` 确实还在（`loop.py:982`），但它唯一的外部用途是给 CLI 当开关：

```python
# threadkeep/cli/commands.py:405
if agent_loop.memory_extractor_provider is not None:
    session_end_consumer = _finish_memory_review   # 只借它判断要不要挂回调
```

**结论**：凡是引用"批次 / 游标 / 认领租约 / 8000 字符截断"的分析，对 v2 均无效。

---

## 1. 现状基线（读本文前必看）

### 1.1 两套提取，只有一套在跑

| 链路 | 入口 | 状态 | 产出 |
|---|---|---|---|
| `MemoryReview`（`write_review.py`） | `_review_hook` → 每轮 `after_run` | **在跑** | `runtime_memory` + 项目文档 |
| `MemoryExtractor`（`extractor.py`） | `MemoryExtractionHook` | **不再装配** | `memories`（SPO）+ episode（已退役） |

### 1.2 在跑的那套：参数与形态

| 环节 | 实际行为 | 参数 / 位置 |
|---|---|---|
| 攒轮次 | 每轮结束把 `(用户原文, 助手回复, 工具名)` 入队，各截断 | `_MAX_TURN_CHARS = 1500`，`write_review.py:60` |
| 窗口 | 只保留最近 8 轮，超出丢最老的 | `_MAX_TURNS = 8`，`write_review.py:59` |
| 是否值得抽 | 打分 ≥5 且满足至少一项长度/工具条件 | `_eligible`，`write_review.py:113-129` |
| 触发 | 静默 30 秒；期间有新轮次则取消 | `idle_seconds=30`，`write_review.py:186` |
| 冷却 | 失败不清队列，300 秒后可重试 | `cooldown_seconds=300`，`write_review.py:187` |
| 次数封顶 | 单会话最多 20 次，达到后清空队列 | `max_reviews=20`，`write_review.py:188` |
| 模型调用 | 一次，温度 0，输出上限 2000 token，超时 45 秒 | `write_review.py:305-325` |
| 输出目的地 | `profile` / `working` / `document`，后两者互斥 | `write_review.py:329-345` |
| 证据约束 | `evidence` 必须是**当轮用户原话**的子串且 ≥4 字符 | `_candidate`，`write_review.py:138-168` |
| 去重 | 归一化后**字面完全相等**才算重复 | `_duplicate`，`write_review.py:175-176` |
| 替换 | `replaces` 必须是当轮用户原话的子串，且该段必须是某条 `runtime_memory` 的**完整 content** | `write_review.py:163-168`、`runtime.py:337-345` |

### 1.3 三条实际写入路径

| 触发源 | 写入目标 | 经过 `writer` 决策表 |
|---|---|---|
| 空闲复核提取 | `runtime_memory`（user / memory）+ 项目文档 | 否（走 `apply_runtime_mutation`） |
| 用户显式要求「记住」 | `memories`（工具 `memory_space_remember` / `add_memory`） | 是（`memory_admin.py:356`） |
| 运行时记忆容量溢出 | `memories`（type=RULE，`source=runtime_archive`） | 是（`runtime.py:176`） |

**注意**：`memory_write_exclusions` 默认排除 `add_memory` / `memory_space_remember` / `memory_remember` 三个工具，只有用户当轮明确说"记住"才放开（`write_review.py:76-86`）。所以**第一条路径是常态，第二条是例外**。

### 1.4 已下线但仍留在代码里的东西

| 残留项 | 位置 | 影响 |
|---|---|---|
| `MemoryExtractionHook` | `agent/hooks/memory_extraction.py` | 无人装配，注释仍在描述 120 秒触发 |
| 批次协议实现 | `extractor.py` 的 `process_request` / `_ensure_batch` / `_execute_batch` / `_finalize_batch` | 不可达 |
| 批次表与进度表 | `memory_extraction_batches`、`session_extraction_state` | 只写不读 |
| `episode_output` / `episode_checkpoint_at` 列 | `memory_extraction_batches` | 恒空 |
| `EPISODE_EXTRACTION_PROMPT` | `prompts.py:137` | 仅被不可达分支 import |
| `memory_idle_seconds`（默认 120） | `config/schema.py:337-344` | **配置项与实际 30 秒脱节**，注释仍写"触发 MemoryExtractor" |

---

## 2. 与 engram 的差异重估

| 维度 | engram | threadkeep v2 |
|---|---|---|
| 谁决定记 | 对话中的 agent 随时 `mem_save` | 独立复核器，空闲后跑 |
| 主动写入 | 唯一途径 | **默认禁止**，需用户明说 |
| 输入单位 | 一次调用的 title + content | 最多 8 轮对话，每轮 1500 字符 |
| 输出形态 | 单一 `observations` 表 | 三个目的地，带互斥约束 |
| 重复判定 | 幂等键 + 内容哈希 + `topic_key` | 归一化字面相等 |
| 演进机制 | `topic_key` 覆盖，版本 +1，旧版入版本表 | `replaces` 就地改写，**无版本**，且需用户逐字复述 |
| 容量 | 只增不减（软删除） | 硬上限 4 KiB / 10 KiB，溢出转冷记忆 |
| 分支感知 | 无 | `branch_only`，规则仅当前分支可见 |
| 失败恢复 | 台账 + 409/410 重放 | 不清队列，冷却 300 秒 |

**三条判断：**

**① 入口比 engram 严谨，演进几乎失效。**
证据约束（必须是用户原话）、互斥裁决（working 与 document 只能出一）、`critical` 必须命中强规则词（`_CRITICAL_RULE`），这三条 engram 都没有。但 `replaces` 要求"用户当轮逐字复述旧条目完整原文"，真实对话里几乎不成立——所以演进机制**形式存在、实际不触发**。

**② 没有版本链，且缺在 `runtime_memory` 上。**
`replace` 是就地改写（`runtime.py:382-388` 只回执 `from`/`to`），旧内容查不回来。

**③ 容量上限让"不演进"有了量化后果。**
`user` 4 KiB、`memory` 10 KiB（`runtime.py:35-36`）。同一规则说五种措辞 → 占五个槽位 → 满了按 `importance` + 时间淘汰，被淘汰的工作规则转成 `memories` 里的一天冷记忆（`_archive_working_entry`）。于是**库里同时存在一条现行规则和若干条已过时的归档版本**。

---

## 3. 需求清单

### R0 — 下线旧提取链路 `P0`

**现象**

`MemoryExtractor` 整套（约 2600 行）在 v2 不可达，但三个地方仍把它当真：钩子模块还在描述 120 秒触发、配置项还在声称控制它、CLI 还拿 provider 当开关。新读者按注释理解系统，必然得出错误结论——本文件早先版本就是实例。

**目标**

让"代码里有什么"和"跑的是什么"一致。分批删，不要求一次到位。

**改动**

1. **拆装配**（低风险，先做）
   - 删除 `_ReviewTurnHook` 之外对 `MemoryExtractor` 的暴露：`loop.py:376-378` 的 `memory_extractor_provider` property 与 `loop.py:982` 的赋值。
   - `cli/commands.py:405` 改为判断 `agent_loop.memory_review_available`（新增只读 property，内部就是 `self._memory_review is not None`）。
2. **清配置**
   - `memory_idle_seconds` 标 deprecated 并从注释里删掉 extractor 描述；新增 `memory_review_idle_seconds`（默认 30）接到 `MemoryReview.__init__` 的 `idle_seconds`。
   - 不要直接把 120 接到新链路上——那会把触发延迟从 30 秒拉到 2 分钟，行为变化远大于本次清理范围。
3. **删实现**（确认无引用后单独 PR）
   - 删除 `agent/hooks/memory_extraction.py` 及 `hooks/__init__.py` 的导出。
   - 删除 `extractor.py` 的批次入口四个方法；`_llm_extract`、`_system_extract` 等纯函数若无调用方一并删。
   - 删除 `EPISODE_EXTRACTION_PROMPT` 与 episode 序列化函数。
4. **表先脱钩不删**
   - `memory_extraction_batches`、`session_extraction_state` 保留只读，删表另开 migration（`episode` 行同理）。理由：迁移不可逆，且老库可能有排障价值。

**验收**

- `grep -rn "MemoryExtractionHook" threadkeep/` 只剩 0 处。
- 一次空闲提取**只发起 1 次** LLM 调用（mock runtime 断言调用次数）。
- `memory_idle_seconds` 不再出现在任何注释的"触发"描述里。
- 删除的测试用例在 PR 描述里逐条列出，不静默移除。

---

### R1 — 演进闭环：重复要合并，不是丢弃 `P1` `算法`

**现象**

三道关卡串起来看，结果是"同一件事换个说法就会堆积"：

| 环节 | 现状 | 后果 |
|---|---|---|
| 判重 | `_duplicate` 是 `casefold` + 空白归一化后的**全等比较** | 措辞略变就不算重复 |
| 命中后 | `_write` 直接 `return` | 字面完全相同 → 丢弃（既不合并也不刷新） |
| 未命中 | 新增一条 | 措辞不同 → 占新槽位 |
| 替换 | `replaces` 必须是当轮用户原话子串，且等于某条完整 content | 用户逐字复述旧条目才可能触发 |

再叠加容量上限（4 KiB / 10 KiB）：槽位满了，最早那条被归档成冷记忆。**于是"更新"变成了"挤出去"**。

**目标**

同一件事的新说法应该**更新那一条**，而不是新增一条、把旧的挤到冷存储。

**方案（推荐 A，B 为长期）**

**A. 把候选 id 回传给模型，让它选要替换哪一条**

现在 `_write` 已经检索了候选，但只用于字面比较：

```python
# write_review.py:403
semantic = search_memories(conn, query or content[:200], workspace_ids=..., limit=8, ...)
if any(_duplicate(content, row.content) for row in semantic):
    return
```

改成两步：

1. `_extract` 阶段先按候选的 `query` 检索 `runtime_memory`（同 target + workspace），把 `(id, content)` 前 N 条塞进 prompt。
2. 模型输出增加 `supersedes_id`；只有该 id 出现在本次候选列表里才允许走 `replace`。
3. `replace` 时以**候选的 content**（服务端已有）作 `old_text`，不依赖模型复述。

好处：模型做"选一个 id"比"背一段原文"稳定得多；`old_text` 由服务端提供，彻底消除"抄错即失败"。
代价：多一次检索（本地，无模型成本）+ 提示词变长。

**B. 给 `runtime_memory` 加 `topic_key`（engram 原样）**

模型自己产出稳定的 key，同 key 覆盖。零额外往返，但依赖模型两次给出同一个 key——中文规则场景下不稳定，需要评测验证。

**版本链（两方案共用）**

- `runtime_memory` 加 `revision INTEGER NOT NULL DEFAULT 1`。
- 新增 `runtime_memory_versions(id, entry_id, revision, content, importance, changed_at, source)`。
- `replace` 前先快照旧行，再更新。语义对齐 engram：**改写不等于重新验证，不刷新任何"到期"字段**。

**算法口径（必须先在评测集上定）**

- A 方案：什么条件下允许模型选 `supersedes_id`（相似度阈值？候选必须 ≤N 条？）
- B 方案：key 的一致性由谁保证（模型 / 规则 / 人工）
- 两者都要回答：**误合并的代价**（把两条不同的规则合成一条）是否高于重复堆积。

**验收**

- 同一规则用三种措辞连写 → `runtime_memory` 只有 1 条，`revision=3`，版本表 3 行。
- 容量不增长（同场景下总字节数与单条持平）。
- 冲突场景：两条真不同的规则不会被误合并（用 10 组近义/异义对照集测）。

---

### R2 — 窗口与封顶要可观测 `P1`

**现象**

两处静默丢弃，都是"丢完不留痕"：

```python
# write_review.py:264
del state.pending[:-_MAX_TURNS]        # 超出 8 轮，丢最老的，无记录
```

```python
# write_review.py:256
if state.attempts >= self._max_reviews:
    state.pending.clear()               # 达到 20 次，清空队列，无记录
```

后果：长任务里靠前的关键决策（比如"为什么选这个方案"）在 8 轮之后就不再有任何机会被提取，而且**事后无法判断是"没抽到"还是"根本没送进去"**。

**目标**

不要求提高上限（那是产品决策），但要求**丢弃可观测**。

**改动**

1. `_MAX_TURNS`、`_MAX_TURN_CHARS`、`max_reviews` 提为构造参数，默认值不变。
2. 两处丢弃都打结构化日志：`session_key`、丢弃轮数、丢弃字符数、当前 attempts、原因（`window_overflow` / `review_cap`）。
3. 若已有观测通道（`obs.emit`），同步发一条 `memory_review_dropped` 事件，便于聚合统计。
4. 可选：达到 `max_reviews` 后不永久停摆，改为"冷却 1 小时后重置计数"——但这会改变成本曲线，需产品确认，本文只记录不动手。

**验收**

- 构造 12 轮对话 → 日志里能看到"丢弃 4 轮 / N 字符 / window_overflow"。
- 构造 21 次审查 → 能看到 `review_cap` 事件且计数准确。
- 单测断言：丢弃不改变已写入的记忆，只影响待审队列。

---

### R3 — `document` 的正文骨架带 `where` `P2`

**现象**

`_PROMPT` 要求 `document` 用 Markdown，但不规定结构。结果同一类流程文档每次写法不同，检索靠全文撞词，`where`（改哪个文件、在哪验证）没有固定位置。

早先版本把"四维正文"写在 `memories` 上，现已不适用——`profile` / `working` 是短句（≤2000 字符、单条规则），套四维反而累赘。**只有 `document` 值得上结构。**

**改动**

在 `_PROMPT` 的 `document` 段加骨架要求：

```
content 使用 Markdown，按以下小节组织（缺内容的小节可省略）：
## What   一句话结论
## Why    依据或取舍
## Where  相关文件路径 / 函数名 / 配置项
## How    复现或验证步骤
```

`Where` 强制用仓库相对路径（`webui/src/lib/api.ts` 这种），便于后续做"按文件反查文档"。

**验收**

- 连续生成 3 篇同主题文档，`Where` 小节均可被路径检索命中。
- 不破坏现有 `_candidate` 校验（`content ≤ 2000` 字符上限要留意，Markdown 骨架可能超；若超，需放宽到 4000 或对 `document` 单独设限）。

---

### R4 — `importance=critical` 是永久免淘汰 `P2` `算法`

**现象**

`_ARCHIVE_SCORES` 只给 `low` / `normal` 定义归档分（0.4 / 0.6），`critical` **完全没有归档路径**（`runtime.py:45-48`、`201`）。一旦被标 `critical`，这条永远占着 4 KiB / 10 KiB 配额之一。

现有的唯一防线是 `_candidate` 的强词校验：

```python
# write_review.py:156
if item.get("importance") == "critical" and not _CRITICAL_RULE.search(evidence):
    return None
```

`_CRITICAL_RULE = 必须|禁止|绝不能|绝对不要|must|never|required` —— 正则能挡住一部分，但"你必须先跑测试"这种一次性指令也会命中。

**目标**

保留"关键规则不被淘汰"的语义，但要防住配额被永久占满。

**改动（算法口径待定）**

- 方案 1：每个范围（`user` / 每个 `workspace`）限制 `critical` 条数（建议 3），超出时最新的降级为 `normal` 并记一条日志。
- 方案 2：`critical` 也参与淘汰，但排在最后且需要 `updated_at` 超过 N 天才可动。
- 两者都要回答：**降级或淘汰后要不要通知用户**（这些正是"用户明确要求记住"的东西，静默降级可能违背预期）。

**验收**

- 连续写入 10 条 `critical` → 总数不超过上限，且能查到降级记录。
- 真正关键的规则（用户说"绝对不能删 production 数据"）在 30 天后仍在。

---

### R5 — FTS 列权重 `P2` `算法`

**现状变化说明**

早先版本把它列为 `P0`，理由是"语义记忆的主检索路径"。现在 `memories` 的写入方只剩两个（显式工具 + 容量归档），检索主力是 `search_memories` 的向量 + FTS 混合，所以**收益下降但仍不为零**——归档进来的工作规则会长期留在 `memories` 里，靠 FTS 被召回。

**改动**

```sql
bm25(memories_fts, 1.0, 3.0, 3.0, 2.0)   -- content, subject, predicate, tags
```

- 位置：`repository.py:1198`，列顺序见 `database.py:115`。
- 权重是起点：先 3.0 / 2.0，用评测集再定。
- **不要**把 `importance_score` 搬进 bm25，那是 rerank 的职责。

**验收**

- `threadkeep/evaluation/memory/` 上 MRR 与 Recall@5 不低于改动前；任一指标降 >2% 回滚。
- 单测：构造"subject 命中 vs content 命中"两条，断言前者更前。

---

### R6 — `confidence` 仍是占位 `P2` `算法`

**现状**

| 事实 | 位置 |
|---|---|
| 默认 0.5 | `models.py` / `database.py:44` |
| 唯一被显式赋值的路径：容量归档写 `1.0` | `runtime.py:163` |
| 没有任何地方按来源或证据累加 | 全仓无计算逻辑 |

**改动**

早先版本的分档方案仍可用，但优先级下调：`memories` 已不是自动写入的主路径，`confidence` 目前只影响工具显式写入的那批记录。

1. 按来源分档（工具验证 0.9 / 归档规则 0.8 / agent 显式 0.5 / 未验证口述 0.4）。
2. 幂等命中累加证据，`+0.05` 上限 1.0。
3. rerank 里给 **≤5%** 乘性权重，且必须在相关性筛选之后。

**验收**

- 四种来源落库后分档正确；重复写入 3 次后为 0.85。
- 评测集 Recall@5 不下降。

---

### R7 — 子 agent 结论捕获通道 `P3 / backlog`

**只记录，不排期。**

engram 用 `SubagentStop` hook 把子 agent 输出的 `## Key Learnings:` 段落正则抽出，**零额外 LLM 调用**。threadkeep 没有这条通道。

若启用，注意两点：

- 正则门槛是硬性的（≥20 字符、≥4 词、编号或 `-` 列表），中文段落式总结会**静默抽不到**，需要中文友好的切分。
- 抽到的内容仍是"未验证陈述"，若将来恢复 `memories` 的自动写入，必须走低 `confidence` 档。

---

## 4. 移交 P2 的三条（本文不重复实现）

这三条属于衰减/复核批次，且已有独立评审记录，本文只做索引：

| 条目 | 问题 | 位置 |
|---|---|---|
| 审查队列无出口 | `review_due` 只有 WebUI 读，agent 拿不到；`metadata["uncertain"]` 无消费者 | `webui/memory_api.py:83`、`writer.py:410`、`memory_graph.py:143` |
| 复核语义被短路 | 归档判定是"到期且留存 < 0.15"，与"到期只是待复核"的契约描述矛盾 | `decay.py:621-631` |
| 召回即续命 | `touch_memories` 只刷 `last_accessed_at`，不刷复核期 | `repository.py:294-313` |

---

## 5. 实施顺序建议

| 顺序 | 条目 | 理由 |
|---|---|---|
| 1 | **R0** | 纯清理，降低后续所有讨论的误读成本。先拆装配、再删实现 |
| 2 | **R2** | 小改动，先把"丢了什么"变成可观测，后面调 R1 才有数据 |
| 3 | **R1** | 核心，但涉及算法口径与表结构，必须单独评审 |
| 4 | R3 + R4 | 提示词与配额规则，可并行 |
| 5 | R5 + R6 | 都依赖评测集，收益偏长期 |

**R0 与 R2 建议同一周完成**：R0 让代码可读，R2 让行为可见，这两件都不改产品语义。

---

## 6. 明确不做

- **不恢复 `MemoryExtractor` 的批次链路**。它解决的问题（断点续跑、幂等重放）在新的"轮次队列"模型里不存在——队列在内存、失败重试靠冷却，没有跨进程进度要持久化。
- **不恢复自动写 SPO 语义记忆**。除非出现明确需求：现在 `memories` 只服务"用户显式要求记住"和"容量归档"两类，语义清晰。
- **不照搬 engram 的纯词法检索**。向量 ∪ FTS 的 RRF 更强，回退是倒退。
- **不照搬 engram 的"过期只打标不归档"**。P2 的留存曲线 + 归档 + 审计更成熟。
- **不照搬 15 分钟去重窗**。`_duplicate` + 证据约束已经比"时间窗 + 内容哈希"更严。
- **不引入 `operation_id` 请求级幂等**。当前没有对外 HTTP 写接口。
- **不删批次表**。先脱钩，migration 另开。

---

## 附录 A — 为什么保留"后台提取"

这一节回答一个反复出现的质疑：**既然有这么多限制，为什么不干脆改成 engram 那样让对话中的 agent 顺手记？**

### A.1 成本没有想象中高

| 你的行为 | 触发次数 |
|---|---|
| 连续聊 30 分钟、20 轮 | 约 1 次（最后静默 30 秒才触发；期间每轮都会重置定时器） |
| 中途停顿 3 分钟 | 2 次 |
| 一天正常使用 | 十几次量级 |

叠加 `_eligible` 打分门槛（≥5 分且满足长度/工具条件），"你好""继续"这类轮次根本进不去。

### A.2 三个不可替代的作用

1. **证据链只存在于第三方视角**。`_candidate` 要求 `evidence` 是当轮用户原话子串——这个校验只有"不在对话里的复核器"做得到，因为对话中的模型既是被告又是证人。
2. **压缩前抢救**。会话被 context 压缩后原文消失，后台复核在压缩前已把结论落库。
3. **一次调用产出三个目的地**，且互斥裁决（`working` 与 `document` 只能出一个）。engram 的 `mem_save` 只产出一条孤立观测。

### A.3 该改的是"抽完怎么存"

问题集中在演进（R1）、可观测（R2）、配额（R4），**不在"该不该抽"**。砍掉后台提取会同时失去证据约束、归属、压缩抢救三样，代价远大于收益。

---

## 附录 B — 归属与防污染（v2 实际机制）

早先版本按 `filters.py` 的四类正则过滤器描述。v2 的防线**换了形式**：不靠事后过滤，靠**证据源约束**——写入前就无法使用不合格的输入。

### B.1 五道校验（`_candidate`）

| 校验 | 规则 | 挡住什么 |
|---|---|---|
| 轮次索引 | 必须是整数且落在本次 8 轮内 | 模型幻觉出不存在的对话 |
| 证据归属 | `evidence` ≥4 字符，且必须是 `turns[turn].user` 的子串 | **AI 自答**（助手的话无法作为证据）、转述、推测 |
| 正文长度 | `content` 非空且 ≤2000 字符 | 长文本倾倒 |
| 重要性 | 必须是三档之一；`critical` 还必须命中强规则词 | 随手把一句话标成永久规则 |
| 分支 | `branch_only` 必须是布尔；证据里出现"只/仅当前分支"却没标 → 拒绝 | 分支限定规则被误当全局 |

`replaces` 另有双条件：必须是证据子串，且证据必须含"改成/改为/替换/更正"类词。

### B.2 这套机制比旧的正则过滤器好在哪

- **结构性而非概率性**：`is_ai_self_talk` 这类正则总有漏网；"证据必须是用户原话"是从信息流上切断了污染源，不依赖模式匹配。
- **可审计**：每条写入都带着原始引用，能回溯到"用户哪句话让它进来的"。

### B.3 仍然存在的两个缺口

| 缺口 | 现状 | 风险 |
|---|---|---|
| 敏感信息无程序化检查 | 仅靠提示词"密钥不写" | 用户把 token 贴在消息里并说"记住这个配置" → 可能落库 |
| 任务指令仍可作证据 | 用户说"帮我查下杭州咖啡店"是合法证据 | 可能抽出"用户喜欢咖啡"。靠提示词"临时任务不写"约束，无程序校验 |

这两条建议并入 R7 之后的新条目，或直接补进 R1 的实现范围——低成本做法是在 `_candidate` 里加一个敏感词/密钥格式正则（复用 `filters.py` 已有规则集，而不是重写）。
