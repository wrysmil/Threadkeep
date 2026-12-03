---
artifact: research
route: roles.web-investigator
skills:
  - source-driven-development
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
source:
  - https://github.com/Gentleman-Programming/engram（克隆于 /tmp/engram-src/gentleman）
  - https://github.com/raya-ac/engram（克隆于 /tmp/engram-src/raya）
  - nanobot/memory/{decay,repository}.py
  - nanobot/memory/retrieval/{reranker,engine,store_adapter}.py
  - .ai-runtime-artifacts/specs/2026-09-17-memory-recall-parity-spec.md
created_at: 2026-12-03
status: complete
---

# Engram 的时间衰减实现，以及对知序语义检索的可用性

> 结论先行：**两个叫 engram 的项目走了两条完全相反的路**。
> `Gentleman-Programming/engram`（Go，用户指定的那个）把「衰减」做成**按类型的复核排期**，不碰检索分；
> `raya-ac/engram`（Python）做成**连续留存分**，并且乘进检索排序。
> 知序的检索层曾明确删掉过「重要性 / 访问次数加权」，**照抄 raya 的做法会推翻一条已写进 spec 的决定**。
> 真正适合知序的是 Gentleman 的路径：**衰减只驱动复核与归档，不污染相关性分**。

## 一、Gentleman-Programming/engram（Go，837 个 .go 文件）

### 1.1 衰减 = 按类型的复核日期，不是打分

`internal/store/store.go:435-465`：

```go
// Decay defaults — months added to now() to compute review_after on new inserts.
// expires_at is NULL for all types in Phase 1.
decayDecisionMonths   = 6
decayPolicyMonths     = 12
decayPreferenceMonths = 3

var decayReviewAfterMonths = map[string]int{
    "decision": 6, "policy": 12, "preference": 3, "config": 3,
    "discovery": 6, "pattern": 6, "architecture": 12, "bugfix": 12,
}
```

关键注释（`:453-455`）：**「These are initial review prompts, not expiration deadlines」**——
`review_after` 是「该复核了」的提醒，不是失效时间；`expires_at` 在第一阶段对所有类型都是 `NULL`。

`MarkReviewed`（`:5046-5082`）按类型重置 `review_after`；没有 decay offset 的类型重置为 `NULL`。
MCP 层（`internal/mcp/mcp.go:678`）暴露为 `action=list`（列出过期的）+ `action=mark_reviewed`。

### 1.2 检索排序：BM25 乘上有界加成

`internal/store/store.go:6517-6537`：

```sql
compositeRank = bm25(observations_fts, 5.0, 1.0, 0.0, 0.0, 0.0, 3.0) * (
    1.0
    + 0.10 * pinned
    + 0.06 * (1.0 / (1.0 + MAX(0, julianday('now') - julianday(COALESCE(last_seen_at, updated_at, created_at))) / 30.0))
    + 0.04 * ((revisions + duplicates) / (revisions + duplicates + 4.0))
)
```

常量（`:443-450`）：`title 5.0`、`content 1.0`、`topic_key 3.0`、`pinned 0.10`、`recency 0.06`、`recencyHalfScoreDays 30.0`、`stability 0.04`、`stabilityDiminishingScale 4.0`。

三个值得学的细节：

1. **乘在 bm25 上而不是加分**。SQLite `bm25()` 返回负值（越小越相关），所以乘 `>1` 的因子等于「更相关」，加权重不会破坏量纲。
2. **recency 用有理函数** `1/(1 + age/30d)`，不是指数。没有下溢、长尾平滑、永远非零。
3. **stability 用饱和比值** `n/(n+4)`，第 5 次修订之后收益迅速递减，避免「反复编辑的条目永久霸榜」。

### 1.3 这套设计对知序的意义

知序的 `reranker.py` 头注释写着：

> 已删除（spec §6.3 / 契约 §4）：多权重自造综合分、关键词重复 boost、冷启动豁免、动作词补罚、**访问次数强化**、自评 usefulness 加权。

而 `2026-09-17-memory-recall-parity-spec.md:171-197` 记录了原因：旧实现「按重要度排序」等于
**把一个与查询无关的顺序当相关性喂给 RRF**（spec 里称为 P3 缺陷）。解法是「让分数退出融合」，
`relevance = rrf / RRF_MAX` 做绝对归一化，RRF 只看名次。

**所以 raya 那套 `score *= (0.8 + 0.4 * importance)` 正是知序已经删掉的东西。** 直接照抄会：
- 让 `relevance` 不再是「与查询的相关性」，下游 `_MIN_COMPOSITE = 0.35` 阈值失去意义；
- 使「访问次数越多排越前」形成自增强回路，冷门但精确的记忆永远出不来。

## 二、raya-ac/engram（Python，27.6K 行）——连续衰减派

`engram/lifecycle.py:84-171`：

| 函数 | 公式 | 备注 |
| --- | --- | --- |
| `retention_l2` | `exp(-0.693 * age_days / half_life)` | 经典艾宾浩斯，50% 在半衰期 |
| `retention_huber` | `t<=0.5` 走指数，之后转线性 | 对「爆发后沉寂」更宽容 |
| `retention_elastic` | `0.3*l1 + 0.7*l2` | 强记忆更强、弱记忆更快归零 |
| `compute_retention` | `half_life / (1 + 2.0*(1-trust))` | 低信任源最多快 3 倍衰减 |

访问强化：`min(0.3, 0.05*ln(1+access_count))` 直接加到留存分上。
检索侧（`retrieval.py:619-632`）：`score *= (0.8+0.4*importance)`、episodic `score *= (0.5+0.5*decay)`、`score *= (1+0.1*ln(1+access))`。

其中 `retention_huber` 的分段曲线值得借鉴——知序现在是最朴素的线性
（`effective = importance − decay_rate × days`），在老记忆上会**过早归零**，而 huber 在远端转线性不至于断崖。

## 三、知序该怎么改（建议，按收益排序）

### 建议 1：衰减继续只驱动归档，不进入相关性分（必须坚持）

保持 `relevance = rrf / RRF_MAX` 的纯名次语义。要体现「新近 / 重要」时，
用 `nanobot/memory/retrieval/reranker.py` 已有的**时效次级排序**（相关名次相同则新记录在前），
而不是乘进分数。这与 Gentleman 把 `rank` 单独投影、不与展示用的重要性混在一起是同一思路。

### 建议 2：把线性衰减换成 huber 分段曲线

`nanobot/memory/decay.py:98-102` 现在是线性。改成：

```
t = age_days / half_life
t <= delta(0.5)   → exp(-0.693 * t)
t >  delta        → max(0, transition - slope*(t - delta))
```

`half_life` 由 `MemoryType` 决定（下表），`delta` 可配置。改动只落在 `decay.py` 一个函数，
`expires_at` 语义不变，归档阈值 `0.15` 不变。

### 建议 3：新增按类型的 `review_after` 复核排期（Gentleman 路线）

这是最贴合知序的一步：知序已有 `memory_consolidate` 每日 cron 与 `memory_consolidate_runs` 审计表，
天然就是复核任务的载体。

| 知序 `MemoryType` | 建议复核周期 | 理由 |
| --- | --- | --- |
| `rule` | 12 个月 | 约定类变化最慢 |
| `preference` | 3 个月 | 偏好漂移最快 |
| `fact` | 6 个月 | 事实会过期但比偏好稳 |
| `experience` | 6 个月 | 经验教训需要复验 |
| `skill` | 6 个月 | 流程随工具版本变化 |
| `error` | 12 个月 | 错误模式通常长期有效 |

新增列 `review_after`（可空）+ `last_reviewed_at`，由盘账任务列出到期条目，交给人或模型确认。
**这一列不参与检索**，只影响「待复核」列表与归档判定。

### 建议 4：信任加权衰减（可选，低成本）

`memories.source` 已有 `manual` / `ai` / `extraction` / `consolidation` 等值。
按 raya 的做法 `half_life/(1 + κ(1-trust))`，`manual=1.0`、`ai=0.7`，
即模型自动抽的记忆比用户手写的衰减快约 1.6 倍。改动同样只在 `decay.py`。

## 四、明确不建议照搬的部分

| 机制 | 为什么不建议 |
| --- | --- |
| 检索分乘 importance / access_count | 推翻 spec §6.3 的决定，且形成自增强回路（见 §1.3） |
| 四通道召回（HNSW + BM25 + 实体图 BFS + Hopfield） | 知序只有 FTS5 + Chroma 两路；Hopfield 与实体图 BFS 是新增子系统，收益未验证 |
| cross-encoder 重排（BGE，+400MB 模型） | `2026-09-16-vector-retrieval-spec.md:157` 已评估过「收益待实测」，暂不引入 |
| 嵌入量化压缩（2/4/8-bit） | 只有向量库很大时才有意义，知序当前规模不需要 |
| 9 因子重要度合成 | 因子间共线性高，且需要情绪效价这类知序没有的输入 |

## 五、与 Stage 3 其它决定的衔接

- `episodes` 彻底下线后，「情节通道」消失，`MemoryLayer.EPISODIC` 那种「情节单独半衰期」的写法在知序不适用——
  衰减只作用于 `memories` 一张表，反而更简单。
- `review_after` 与「彻底下线 episodes」不冲突：它靠 `memories` 自身的类型驱动。
- 工具改名与本节无关，可并行推进。

## Next

建议顺序：① 先把 `decay.py` 的线性换成 huber（单函数、可回退）→ ② 加 `review_after` 列与盘账列表 →
③ 若还需更强的「新近偏好」，只在 `reranker.py` 的次级排序里做，不进相关性分。
待用户确认后再写实施计划。
