# BM25 字段权重消融与内容契约修正

日期：2026-12-04

## 结论

当前 `content / subject / predicate / tags = 1 / 3 / 3 / 2` 予以保留。

这次消融没有发现另一个权重组合能提高现有评测指标。除完全关闭
`subject`、`predicate`、`tags` 的 `1 / 0 / 0 / 0` 外，九个组合在 Practice
和 Holdout 上的 Top1、Recall@5、MRR@5、无答案误返回都完全相同。
`1 / 0 / 0 / 0` 也只改变 Practice 中 5 条查询的返回顺序，没有改变汇总指标。

因此更准确的结论是：

- `1 / 3 / 3 / 2` 是经过当前 108 题验证的透明默认值。
- 现有数据没有证明它显著优于相近权重。
- 不能据此声称这套权重在全部真实数据上最优。

## 评测范围

| 数据集 | 记忆数 | 题数 | 有答案 | 无答案 |
| --- | ---: | ---: | ---: | ---: |
| Practice | 30 | 84 | 66 | 18 |
| Holdout | 22 | 24 | 12 | 12 |
| 合计 | 52 | 108 | 78 | 30 |

评测只使用隔离临时 SQLite 和 Chroma 索引，不读取或写入真实
`memory/state.db`。向量模型使用：

`C:\Users\Huangqh\.cache\huggingface\hub\models--BAAI--bge-small-zh-v1.5\snapshots\7999e1d3359715c523056ef9478215996d62a620`

每个权重组合同时运行两种模式：

- `keyword`：只运行 FTS5 + LIKE 词法召回。
- `smart`：词法召回与向量召回各生成一路名次，再按 RRF `k=60` 融合。

## 权重网格

| 名称 | content | subject | predicate | tags |
| --- | ---: | ---: | ---: | ---: |
| uniform | 1 | 1 | 1 | 1 |
| current | 1 | 3 | 3 | 2 |
| strong structured | 1 | 5 | 5 | 3 |
| mild structured | 1 | 2 | 2 | 1 |
| subject only | 1 | 5 | 1 | 1 |
| predicate only | 1 | 1 | 5 | 1 |
| tags only | 1 | 1 | 1 | 5 |
| no structured fields | 1 | 0 | 0 | 0 |
| no tags | 1 | 3 | 3 | 0 |
| content heavy | 3 | 1 | 1 | 1 |

## 指标结果

除 `no structured fields` 外，其余组合的全部指标相同，因此下表用共同结果表示。

### Practice

| 模式 | Top1 | Recall@5 | MRR@5 | 无答案误返回 |
| --- | ---: | ---: | ---: | ---: |
| keyword | 52 / 66 | 75.8% | 0.795 | 3 / 18 |
| smart | 59 / 66 | 91.7% | 0.929 | 10 / 18 |

### Holdout

| 模式 | Top1 | Recall@5 | MRR@5 | 无答案误返回 |
| --- | ---: | ---: | ---: | ---: |
| keyword | 1 / 12 | 4.2% | 0.083 | 2 / 12 |
| smart | 12 / 12 | 95.8% | 1.000 | 12 / 12 |

Holdout 的 `smart` 在 12 个有答案问题上都把正确记忆排到第一，但也对 12 个
无答案问题全部返回了候选。这说明向量路显著补足了自然问句召回，同时现有
相关性门槛不能把该 Holdout 中的无答案问题可靠地判空。

## 为什么权重影响很小

生产词法排序不是直接按 BM25 排完就结束。当前排序键依次为：

1. 技术标识符是否有边界精确命中。
2. 完整查询命中的最高字段优先级：`subject/predicate > tags > content`。
3. 查询词覆盖数。
4. 是否取得原始 BM25 分。
5. 乘入新鲜度后的 BM25 分。
6. 记忆 ID。

权重只影响第 5 步的原始 BM25 分。大多数候选在前三步已经分出次序，只有深层
同分时才轮到 BM25，所以普通非零权重之间的差异被吸收。

Practice 的 84 道题中有 48 道产生原始 FTS 命中，Holdout 的 24 道题中只有
4 道产生原始 FTS 命中。Holdout 主要依靠向量路召回，进一步削弱了字段权重对
最终结果的影响。

## 实现

`nanobot/memory/repository.py` 增加模块级常量：

```python
_LEXICAL_BM25_WEIGHTS = (1.0, 3.0, 3.0, 2.0)
```

查询时动态生成 FTS5 权重表达式：

```python
weights = ", ".join(str(float(weight)) for weight in _LEXICAL_BM25_WEIGHTS)
filters = [
    "memories_fts MATCH ?",
    f"memories_fts.rank MATCH 'bm25({weights})'",
]
```

消融脚本在同一索引上临时替换该常量，不需要为每个组合重建 SQLite 或向量库。
新增回归测试确认修改常量会真实进入生产 SQL，默认值仍为
`bm25(1.0, 3.0, 3.0, 2.0)`。

## What / Why / Where / Learned 契约

此前的提示词把“content 必须以 subject 开头”写成所有记忆都必须满足的规则，
而技术记忆规范允许正文从 `## What` 开始。二者在文字契约上存在冲突。

实际代码没有新增 `content.startswith(subject)` 硬校验，所以已有技术 Markdown
不会被这条规则直接拒收；但提示词本身仍会让抽取模型产生错误理解。现已改为：

- 普通单段记忆应在开头清楚出现 `subject`。
- 未验证的用户陈述可以使用“用户报告/用户表示 + subject”的归属前缀。
- 结构化技术记忆可以从 `## What` 开始，但 `subject` 仍填语义主语，并应在
  What 段清楚出现。
- `experience` 以及明确标为 `EXPERIENCE / SKILL / ERROR` 的可复用过程，
  允许“先 X 再 Y”式内容，不受主语开头约束。
- `What / Why / Where / Learned` 仍属于 `content` 内的普通 Markdown 文本，
  不是新的数据库字段。

提示词修复不会回填历史记录。历史数据中 `subject` 为空的记录仍按原有兼容逻辑
处理，画像投影会在主语为空时回退检查正文开头。

## 产物

- 消融脚本：`ablation.py`
- 权重诊断脚本：`diagnose_weights.py`
- 原始指标：`results.json`
- FTS 命中与顺序变化诊断：`diagnose.json`
