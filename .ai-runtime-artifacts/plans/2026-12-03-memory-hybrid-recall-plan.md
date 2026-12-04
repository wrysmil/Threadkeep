---
artifact: implementation-plan
route: superpowers:writing-plans
skills:
  - writing-plans
skills_evidence:
  - C:/Users/Huangqh/.codex/skills/writing-plans/SKILL.md
dispatch: .ai-runtime-artifacts/plans/2026-12-03-memory-hybrid-recall-dispatch.md
source:
  - .ai-runtime-artifacts/specs/2026-12-03-semantic-memory-implementation.md
  - .ai-runtime-artifacts/contracts/2026-12-03-contract-semantic-memory.md
  - .ai-runtime-artifacts/research/2026-12-03-memory-retrieval-alignment.md
  - .ai-runtime-artifacts/research/2026-12-03-memory-retrieval-benchmark/report.md
created_at: 2026-12-03
status: completed
approved: true
---

# 知序按需记忆检索实施计划

用户在会话中明确要求「开始实现，分多个Agent」，随后要求「继续完成任务」。最终验收以隔离工作树中的集体测试和审查记录为准。

实现经审查后将 FTS 查询词保留为最多 48 个，带前导通配符的字面补召回缩减到最多 8 个词。词法排序依次比较技术标识符的精确匹配、完整命中的字段、词覆盖数、是否有 BM25、经新鲜度调整的 BM25 和 ID。多词中文关键词要求匹配来自至少两个显式词组，避免同一个实体的重叠 n-gram 独自满足覆盖门槛。

真实模型首轮评测后，自然问句门槛由 0.60 调至 0.40，短词与普通关键词维持 0.60。多词中文查询若有完整关键词命中主体、谓词或标签，也可在 0.40 起参与向量融合。向量层为旧索引和失效记录预取最多 `min(window, 50)` 条。SQLite 完成校验后，最多 `window` 条候选参与融合。

**目标**　让 Agent 和 WebUI 的语义记忆检索都能找回中文短词、代码标识符与相近问法，并在证据不足时返回空结果。旧记录沿用原有字段和正文。

**实现方式**　`keyword` 与 `smart` 共用词法候选，`smart` 额外召回并筛选向量候选，然后沿用现有 RRF。`What / Why / Where / Learned` 作为 Markdown 写入 `content`。BM25 使用现有字段，确认时间只调整已命中的词法候选名次。

**技术栈**　Python ≥3.11、SQLite FTS5 `unicode61`、现有 Chroma 1.5.9 向量索引、pytest、项目内记忆评测样本。

## 一、入口和交付边界

| 现有入口 | 本次调整 |
| --- | --- |
| Agent `memory_space_recall` | 经原 `recall_semantic` 使用新的候选筛选和排序。保留 `id`、`content`、`type`、`workspace_id`、`relevance` 及 `limit` 的兼容语义。 |
| WebUI `GET /api/settings/memory/semantic/recall` | 复用同一检索逻辑和工作区过滤。沿用现有完整正文和只读行为。 |
| `keyword` / `smart` / `basic` | `keyword` 用新词法顺序，`smart` 用词法和向量融合，`basic` 继续按正文子串查找。 |
| `What / Why / Where / Learned` | 技术记忆可按段写进 `content`，段名与路径仍是正文文本。`Where` 里的路径按正文权重 `1.0` 参与检索。已有 `subject`、`predicate`、`tags` 按各自权重计算。 |

本批聚焦候选召回、质量筛选和排序。按 ID 精读、工具输出预算及生命周期变更另行评估。现有工作区、类型和有效记录条件继续以 SQLite 为准。`search_memories` 现有管理、去重和写入审查调用继续走原路径。

## 二、算法和参数

```text
query → 确定工作区、类型和有效记录范围
      ├─ FTS5 加权 BM25 + 有界字面匹配 → 按 ID 合并 → 词法排序
      └─ 向量检索 → 原始相似度门槛 → SQLite 验证 → 向量排序
smart   → RRF 融合 → 按 limit 截取 → 返回
keyword → 词法列表 → 按 limit 截取 → 返回
```

### 词法召回与 BM25

1. 长句保留原查询作为一个可匹配短语，同时生成去重的查询词。中文保留短词，对长串生成二字、三字窗口。混合查询保留英文词、代码标识符与路径。原查询、实体和标识符优先进入候选词列表，总数沿用当前回退上限 48。查询词逐个转义并绑定到 `MATCH`，字面查询按绑定参数处理 `%`、`_` 与反斜杠。英文独立短词按词边界核验，`Go` 不能只靠 `mango` 入选。
2. FTS 和字面匹配各自查找，按 ID 取并集。短中文词或纯标识符要求字面命中或 FTS 整词命中。长句接受完整短语命中，或至少覆盖 `max(2, ceil(有效查询词数 × 0.15))` 个有效词。泛化问法中的疑问词和通用填充词从覆盖分母剔除。保留现有中文回退的有效案例，并用独立测试调整覆盖参数。
3. FTS5 的词频按列加权。列顺序固定为 `content / subject / predicate / tags`，权重为 `1 / 3 / 3 / 2`。索引稀有度与长度修正交给 FTS5。FTS5 返回的分数越小越相关。

```text
f(q, d) = Σ(字段权重 × 查询短语在该字段出现的次数)
raw = FTS5.bm25(memories_fts, 1.0, 3.0, 3.0, 2.0)
```

对原型中的 `title`、`topic_key` 做生产适配时，使用知序现有字段，原型里的手工标题和主题键不向正式库补写。现有 `unicode61` 对连续中文的整词处理由独立字面路补足。离线原型曾在索引内写入二字和三字片段，本批生产索引沿用现有 DDL，实际效果以入口评测为准。[SQLite FTS5 BM25](https://sqlite.org/fts5.html#the_bm25_function)

### 新鲜度和稳定性

```text
confirmed_at = 最新的可信时间(created_at, last_reviewed_at)
days = max(0, (now - confirmed_at) / 86400 秒)
recency = 0.06 / (1 + days / 30)
stability = 0.04 * n / (n + 4)
lexical_score = raw * (1 + recency + stability)
```

- 当前批次 `n=0`。`metadata.evidence_keys` 为写入幂等与遗忘抑制服务，最多保存 8 个键。`metadata.previous_content` 只保留一次旧值。这些数据无法还原可信修订次数或独立确认次数。公式保留在计划与评测口径中，线上首批只启用可信新鲜度信号。
- `created_at` 和 `last_reviewed_at` 均无合法值时，新鲜度为 0。单次请求固定 `now`，解析成同一时间轴后比较，未来时间按 0 天计算。测试覆盖零天约 6%、30 天约 3%、90 天约 1.5%。通用 `updated_at` 也会在管理和元数据写入时刷新，访问统计同样只是一条读路径，均给排序加成贡献 0。稳定性后续只计可追溯的正文修订和独立确认，要求幂等去重，旧记录缺少证据时按 0 处理。
- 每条结果先有匹配依据，再进入排序。排序元组依次使用完整字面匹配字段（`subject/predicate > tags > content > 未命中完整短语`）、是否有 BM25（有分在前）、`lexical_score ASC`、覆盖数降序、ID 升序。仅字面命中的 BM25 排序分为空，比较器中的分组键处理这种情况。

### 向量与 RRF

- 复用现有向量模型、索引和相似度计算。向量分是原始余弦从距离转换后的相关度，先剔除非有限、低于门槛、不可见或已失效的候选。阈值先验证 `0.60`，也对照 `0.55 / 0.65 / 0.70`。评测阈值按模型确认，作为实现内部参数。
- Chroma 优先按现有 `workspace_id` 和 `type` 元数据缩小检索范围。旧向量缺少过滤所需元数据时，可在受控的候选窗口做无元数据过滤的补召回，逐条经 SQLite 核验。任何一条向量都需先通过权威记录验证才能获得名次。向量初始化或查询失败时，直接走词法。
- 候选窗口按本次 API 请求量计算，初值 `max(20, min(3 * limit, 150))`。向量路因旧数据补查时各次查找共享本轮候选上限。同路按 ID 去重后确定 1 起始名次，最终数量沿用原 API `limit`。`recall_semantic` 向 `smart` 和 `keyword` 传入校验后的实际 `limit`，候选窗口只扩大一次，替换现有的多层扩大。

```text
RRF(id) = Σ 1 / (60 + rank_in_route(id))
public_relevance = RRF(id) / (2 / 61)
```

缺席一路的贡献为 0。排序按 RRF 降序，再用 ID 固定同分次序。两路都空时返回空列表。工具显示的 `relevance` 延续排序分语义，入口的弱候选门槛只施加在可解释的词法证据或余弦分上。关键词模式沿用倒数名次分，`basic` 模式语义沿旧。[RRF 论文](https://cormack.uwaterloo.ca/cormack/cormacksigir09-rrf.pdf)

## 三、实施任务

### WU-01　共享词法排序

**文件**　`nanobot/memory/repository.py`、`tests/memory/test_repository_bm25.py`、`tests/memory/test_fts_workspace_filter_plan.py`。

- [x] 先在现有测试库插入成对样本。字段权重测试让两个记录长短一致，「缓存」分别出现在正文与主体。时间测试让同分记录在 2026-12-03 查询时分别刚复核、30 天前复核，断言前者靠前。另加一条近期访问但半年未复核的记录，读取次数和时间不应影响上述关系。
- [x] 添加已有 FTS 命中仍须找回正文子串的用例。一条正文恰好是「缓存」，另一条正文为 `**Where** 发布缓存模块`。搜「缓存」时两条均在结果里。增加 `Go` 与 `mango`、`CI`、`src/auth/middleware.ts`、带 `%_` 的字面查询、跨项目、过期和历史版本样本。
- [x] 在 `repository.py` 提供共享的词法召回入口，例如 `search_lexical_recall(conn, query, *, keywords=None, limit, workspace_ids, type, include_inactive=False, now=None) -> list[tuple[Memory, float]]`。关键词及 `smart` 的词法入参按同一规则准备。保留 FTS 驱动的 `CROSS JOIN` 和参数绑定，复用 `current_memory_sql` 与工作区谓词。两路候选按 ID 合并后排序，返回归一化词法分供内部跟踪，调用方保留已有公开评分语义。
- [x] 公用排序函数遵守第二节的排序顺序。写一对弱正文命中和强结构字段命中，给前者最新复核时间，确认 6% 加成不会让明显较弱的条目反超。测试时钟冻结而非等待真实日期。
- [x] 运行 `python -m pytest -q tests/memory/test_repository_bm25.py tests/memory/test_fts_workspace_filter_plan.py tests/memory/test_repository_workspace_filter.py tests/memory/test_natural_language_recall.py`。预期字段、短词、排序和工作区测试通过，并确认 `EXPLAIN QUERY PLAN` 继续由 FTS 虚拟表驱动。

### WU-02　向量质量门槛与融合

**文件**　`nanobot/memory/retrieval/store_adapter.py`、`nanobot/memory/vector/store.py`、`tests/memory/retrieval/test_store_adapter_union.py`、`tests/memory/vector/test_store_degradation.py`。

- [x] 先用固定向量结果构造回归用例。仅返回余弦 `0.00` 的向量时应为空。余弦 `0.88` 且当前有效的向量独有记录应该仍可召回。低向量分但有合格词法命中的记录应保留词法贡献。向量失效或不可用时，正确词法条目仍可达。
- [x] 给 `VectorStore.search` 增加可选工作区和类型过滤。多个工作区复用仓库已有的 `$in` 写法。如果已有元数据查询失败或旧索引返回不足，按约定的有界窗口补查，对结果去重，再由 SQLite 验证。
- [x] 在 `MemoryStoreAdapter.search_semantic_scored` 复用 WU-01 的词法入口。先按余弦和数据库作用域筛选向量，再把两个已排序的 ID 列表送入现有 `rrf_scores(..., k=60)`。保留 SQLite 回表验证、公开分数上限和降级逻辑。
- [x] 验证可见候选名次在过滤后重新连续编号。准备其他工作区的高余弦、当前工作区的低余弦或已过期项在前的序列，确认这些项不会占用融合排名。验证重复 ID 只在单路贡献一次，双路首位为 `2/61`，空路和同分稳定。
- [x] 运行 `python -m pytest -q tests/memory/retrieval/test_store_adapter_union.py tests/memory/retrieval/test_semantic_vector_recall.py tests/memory/vector/test_store_degradation.py tests/memory/test_evaluation_clock.py`，预期向量、RRF、降级与时钟用例通过。

### WU-03　按需入口与 Markdown 正文兼容

**文件**　`nanobot/memory/semantic_recall.py`、`nanobot/skills/memory/SKILL.md`、`tests/memory/test_semantic_recall.py`、`tests/webui/test_semantic_memory_api.py`。路由与 Agent 工具在此任务作为验证入口。

- [x] 先写 Agent 工具和 WebUI 的共用样本。一条旧记录保存普通正文，一条技术记忆在 `What` 写结论、在 `Where` 写路径，再按关键词、短中文和完整路径检索。校验同一工作区与类型下两端返回相同的有效记忆 ID。
- [x] `keyword` 经 WU-01 的共同入口，`smart` 经 WU-02 的候选融合，`basic` 保留字面查询。归一化与限额保持现有请求契约。规范化后的 RRF 分保留数值类型，Agent 继续按当前方式记录已返回条目的访问，WebUI 查询只读。访问计数不进入排序。
- [x] 在现有 Agent 记忆说明给出技术资料的 Markdown 正文示例。选择需要说明原因、位置或复用经验的记录使用对应小标题，简单事实仍允许一段普通正文。`What / Why / Where / Learned` 只作为 `content` 的写法。
- [x] 运行 `python -m pytest -q tests/memory/test_semantic_recall.py tests/agent/test_semantic_memory_tools.py tests/webui/test_semantic_memory_api.py tests/webui/test_semantic_memory_routes.py`。预期两个真实入口、旧记录、只读查询、空结果、参数验证和工作区隔离均通过。

### WU-04　基线对照与交付验收

**验证对象**　Agent `memory_space_recall`、WebUI 当前召回 API、现有评测夹具和受控的本地向量索引。验收结果写入隔离工作树中的 `.ai-runtime-artifacts/verifications/2026-12-03-memory-hybrid-recall-collective-test.md`。

- [x] 用相同语料、相同查询、相同模型跑改前与改后基线。沿用已有原句 32 题、配对关键词 32 题及短查询 12 题，按组分别报告。先在开发组比较门槛候选，再固定所选门槛，用另一组独立题核对。已看过的 32 题用于回归和差异排查。
- [x] 记录 Top 1、Recall@5、MRR@5、无答案误返回次数和召回耗时。验收以通过已列回归用例、无工作区或历史版本泄漏、无答案误返回不高于现状为基本条件。整体 Recall@5 和 MRR@5 各组与改前对照，下降超过 2 个百分点时保留复现样本，定位是预处理、候选门槛还是排序导致，再调整并用独立集复核。
- [x] 跑一对接近的词法命中和一对相差较大的词法命中，分别对比关闭和开启新鲜度后的次序。报告应区分加权 BM25、短词补召回、向量门槛和新鲜度的效果，不将某个环节的收益归到另一个环节。
- [x] 核查该批只涉及有界的检索改动。出现性能回退时先检查 FTS 驱动查询计划和字面补召回窗口。因新鲜度与向量门槛各有独立计算位置，可按评测结果分别回退参数或对应变更。无需数据库回滚或历史补写。

## 四、后续稳定性计分的接入条件

已有写入入口可以识别内容是否真正改变。后续需要统计稳定性时，优先在 `writer.py` 的显式内容更新和重复证据路径记录来源，使用现有 `metadata` 存经验证的计数或证据键。确立三个验收案例后再启用 `n`。

1. 同一事实来自两个独立、明确的确认，计入一次新增支持证据。
2. 同一写入重试、同一消息被多次抽取或助手复述，计数恒定。正文改变才增加正文修订计数。
3. 旧行无该元数据时读取为 0。候选查找仍只读稳定性数据。若后续支持长期记忆置顶，再单独接入 `+0.10`，需要明确用户置顶行为与解除规则。

## 计划自检

- [x] `What / Where` 继续使用单个正文，字段顺序与现有 FTS5 表一致。
- [x] 词法、有门槛的向量与 RRF 均有独立任务、固定验证用例和真实入口验收。
- [x] 区分了原型索引和生产索引，以及候选阈值和发布依据。
- [x] 明确了可信复核、访问计数、稳定性来源的不同语义。

## 验收

- [完整测试和真实向量对照](D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-03-memory-hybrid-recall/.ai-runtime-artifacts/verifications/2026-12-03-memory-hybrid-recall-collective-test.md)
