---
artifact: research
route: roles.web-investigator
source:
  - Zhixu desktop-app-v2 d067b32d
  - https://github.com/Gentleman-Programming/engram
  - https://github.com/omdsh-dev/dsh-mnemon
  - https://github.com/mnemon-dev/mnemon/tree/v0.2.15
created_at: 2026-12-03
status: complete
---

# 知序记忆检索现状与改动结论

**建议先改 `memory_space_recall`。** 知序已经切换到「运行时记忆常驻、文档和长期证据按需读」，但长期证据入口直接沿用旧的候选融合分，并把候选正文送给模型。首改应保留混合召回，让候选靠真实匹配证据入选，再按名次融合排序，默认给短预览，按 ID 读细节。

## 知序当前走哪条路径

| 入口 | 实际行为 |
| --- | --- |
| 对话开场及后续回合 | `AgentLoop` 把 `pending_retrieved_memory_section` 置空，只计算运行时记忆。Gateway 仍构造 `RetrievalEngine`，传入 `active_retrieval_enabled=False`。`ContextBuilder` 组装时传入 `core_hits=[]`，现有 700 token 上限属于系统提示词的记忆块。 |
| `memory_space_recall` | `smart` 调用 `MemoryStoreAdapter`，取 FTS5/LIKE 与可用向量的名次，用 `Σ 1/(60 + rank)` 融合。`keyword` 走数据库文本查询，`basic` 只检查正文子串，两者返回的分数为 `1/(1 + 零起始名次)`。工具默认 10 条、上限 50 条，逐条返回完整正文，未设工具结果总量上限。 |
| WebUI 检索 | `/semantic/recall` 与工具共用 `recall_semantic`，默认 `record_access=False`。Agent 显式开启 `record_access=True`，返回的候选均更新 `last_accessed_at` 和 `access_count`，这些字段又参与留存。 |
| `document_search` | 独立的当前项目档案搜索，每回合一次、最多 4 条，返回匹配片段和行号。对输入做 NFKC 和空格切词，优先累加同一正文行上全部词的出现次数，正文未命中时才看标题。默认仅搜活跃档案。 |

源码 `nanobot/cli/gateway_runtime.py:604,630–637`、`nanobot/agent/loop.py:2871–2877`、`nanobot/agent/context.py:61,321–327`、`nanobot/agent/tools/memory_search.py:86–125`、`nanobot/memory/semantic_recall.py:15–86`、`nanobot/webui/memory_api.py:260`、`nanobot/memory/project_documents.py:646–750`。

两个问题已用合成样本复现：

1. 搜「缓存」时，库中同时有一条正文为「缓存」和一条「生产环境通过缓存减少请求」。前者命中 `unicode61` 的整词索引，后者只会在子串搜索中命中。FTS 一旦有任意命中就跳过 LIKE，`keyword` 和 `smart` 的文本路都只返回前者。
2. 让同一个向量候选分别以 `0.00`、`0.88` 作为唯一命中，两次都被返回为 `relevance=0.50`。RRF 只接收名次，单路第一名归一化后就是 `0.50`，所以直接给这个字段加统一阈值无法识别弱命中。向量路还在全局 top-K 后才按工作区、类型和当前有效状态回表，其他工作区的候选可能提前占满窗口，最终虽过滤掉，当前项目的候选仍可能被漏掉。

现有评测适配器仍可调用 `RetrievalEngine.retrieve_with_ids`，因此只看旧引擎的评测结果无法证明聊天里真正调用的工具有同样的效果。源码 `nanobot/memory/repository.py:739,858,1153`、`nanobot/memory/retrieval/store_adapter.py:103`、`nanobot/memory/vector/store.py:212`、`nanobot/evaluation/memory/zhixu_adapter.py:577,602,662`。

## Engram 的检索与预算

- `mem_search` 实际使用预览查询，默认 10 条、上限 20 条，正文预览 300 字符。`mem_timeline` 按某条记忆回看同一会话邻近记录，随后可用 `mem_get_observation` 按 ID 读全文。`mem_context` 是独立的最近历史视图，默认 16 KiB、上限 64 KiB，先给统计和提示预留字节再装配主体，最后按 UTF-8 边界裁切。搜索会计会话内工具活动，搜索 SQL 不刷新记忆记录的访问或确认时间。[MCP 实现](https://github.com/Gentleman-Programming/engram/blob/main/internal/mcp/mcp.go#L1266) · [逐层检索文档](https://github.com/Gentleman-Programming/engram/blob/main/DOCS.md#timeline-progressive-disclosure) · [上下文预算实现](https://github.com/Gentleman-Programming/engram/blob/main/internal/mcp/mcp.go#L1994)
- FTS5 的 BM25 列权重为标题 5、正文 1、主题键 3，其余三列为 0。SQL 用负值的 `BM25 × (1 + 置顶加成 + 新鲜度加成 + 稳定性加成)` 升序排，三项上界分别是 10%、6%、4%。只有 FTS 排序表达式使用加成，Store 的 `Rank` 仍投影原始 BM25。它适合微调相近候选，仍需先发生文本匹配。[排序实现](https://github.com/Gentleman-Programming/engram/blob/main/internal/store/store.go#L6162)
- 三字索引以下的查询走带转义的 LIKE。单独搜「认证」或「缓存」时，`rank=0`，按更新时间和 ID 倒序，列权重及加成不参与。带 `/` 先查精确主题键，再查 FTS 或 LIKE。精确条目实际靠先拼接占前排，`-1000` 是该分支的标记值。当精确项占满上限，全文项会被截掉。[查询分流与合并](https://github.com/Gentleman-Programming/engram/blob/main/internal/store/store.go#L6030)

## DSH dsh-mnemon 的分数在哪一层算

核对了本机桌面配置的 `dsh-mnemon` 0.5.47，以及实际安装的 Documents 0.6.1、Native Provider 0.5.11、Memory Spaces 0.5.29 和 Layered 策略 0.5.14。底层 CLI 为 `mnemon` 0.2.15。

| 层 | 计算与排序 |
| --- | --- |
| 项目档案 | NFKC 和大小写归一化，连续中文切成相邻二元词。完整查询命中标题 / 描述 / 正文得 `12 / 7 / 4`，每个词再按首次匹配字段加 `4 / 2 / 1`，词覆盖先达标再按分数和更新时间排序。少于 4 个词至少命中 1 个，4 个词起至少命中 `max(2, ceil(词数 / 4))`。本机实证位置 `dsh-mnemon-source-documents/lib/index.js:26–43,289–340`。 |
| Mnemon CLI | 关键词、可用向量、时间与实体信号产生锚点，从锚点沿图扩展。0.2.15 代码的最终分在有向量时为 `0.30×关键词 + 0.15×实体 + 0.35×余弦相似度 + 0.20×图分`，无向量时为 `0.45×关键词 + 0.25×实体 + 0.30×图分`。被替代记录的最终分乘 `0.25`，仍可查到。 |
| DSH Native Provider | `smart` 扩大候选并读取 CLI 的信号。只要候选中存在正余弦相似度，就主要按余弦重排，用其作为质量判定的输入，被替代项保留降权。全批缺乏正余弦时保留 CLI 原顺序和分数。本机实证位置 `dsh-mnemon-provider-mnemon-native/lib/index.js:228–292`。 |
| DSH Memory Spaces 和模型工具 | 异构 Provider 按各自名次交错，单项融合参考分为 `1/(60 + providerRank)`。`strict-v1` 对声明为归一化相关度的分数按 `0.25 / 0.60` 分层，低分剔除。只有原生名次或缺少分数的候选按单独数量限制，默认最多 4 / 2 条。Layered 策略首查最多 4 条、3600 正文字符，可用不同查询复查一次。整轮最多 6 条、单条 1200 字符、总正文 4800 字符。 |

[Mnemon 0.2.15 打分源码](https://github.com/mnemon-dev/mnemon/blob/v0.2.15/internal/memory/search/recall.go#L58) · [Native Provider 分数说明](https://github.com/omdsh-dev/dsh-mnemon/blob/main/docs/en/guides/memory-providers.md#recall-score-semantics) · [Memory Spaces 阈值](https://github.com/omdsh-dev/dsh-mnemon/blob/main/docs/en/reference/configuration.md#options) · [Layered 策略工作流](https://github.com/omdsh-dev/dsh-mnemon/blob/main/docs/en/reference/workflows.md#agent-recall)

## 改动结论

**第一个改动放在按需语义记忆的结果入口。** 管理页与模型工具复用有结构的候选和排序，在各自入口应用展示与预算。运行时规则继续常驻，项目档案继续独立搜索。利用已有提示词识别「之前怎么做」「当时为什么」等请求，按需调用工具。

1. **把能不能采用和先看哪条分开计算。** 候选保留词法精确命中、关键词覆盖、命中字段、真实余弦相似度和各路名次。先按通道判断证据强度，词法至少满足短词精确匹配或查询词覆盖要求，向量独有候选达到用当前 embedding 样本标定的门槛后再入选。通过后按 `Σ 1/(60 + rank)` 融合，可稳定返回空结果。`relevance` 如需兼容旧调用方，明确它是排序分，同时提供简明的命中依据。冷暖、访问频次和重要性不进入首版质量门槛。
2. **补中文短词和标识符召回。** 保留已有 FTS，并为短中文词和中英混查增加有界的字面召回，与 FTS 结果按 ID 取并集。两字词要求精确子串命中，中文长句结合有界二元词与覆盖要求，避免单个常用词带出整库。先复用已有 `subject`、`predicate`、`tags` 给结构化命中适度加权，正文关系强弱和字段权重用样本复核。尽早应用工作区、类型和有效状态过滤，避免不可见向量占满候选窗口。
3. **给 Agent 做预览和精读。** 首次最多 4 条，每条预览最多 300 字符，整次预览响应建议以现有 700 token 量级为起点，并计入 ID 和元数据。返回稳定 `id`、命中依据与截断标记。确有需要再按 ID 读单条，重新验证工作区与有效状态。同查询回放，证据不足允许一次不同查询，共享回合输出预算。候选检索只读，明确采用或精读时再按同回合去重记访问，避免误召回延长留存。
4. **下一批再改档案的中文词覆盖。** 档案已有预览和回合限制，下一批可复用词法分析规则，补标题、简介和正文的梯度权重。现有 `memory_space_related` 足以支持按已知 ID 查关系，先用真实样本测「为什么」类问题的缺口，再判断图扩展的收益。

验收从实际 `memory_space_recall` Agent 工具和 WebUI 召回 API 走。覆盖两字词和 FTS/子串并存、`CI` / `Go` 与中英混查、同义召回、无结果、跨工作区、已被替代记录和长文本。与现状对照 Recall@5、MRR、无关查询误召回率及响应 token，同时检查弱命中不更新留存访问字段。

## 本轮验证

- 知序现有召回、BM25、运行时注入、下线兼容、项目档案和融合相关用例 55 项通过。
- 两组负例通过临时库和固定返回的假向量复现。真实 embedding 阈值、用户数据召回质量及结果 token 收益仍待实现后用同一套样本对照。
