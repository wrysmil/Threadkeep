---
artifact: verification
route: orchestration:dispatcher-workflow -> batch-closeout
skills:
  - verification-before-completion
skills_evidence:
  - .claude/skills/verification-before-completion/SKILL.md
source:
  - .ai-runtime-artifacts/plans/2026-12-03-memory-hybrid-recall-plan.md
  - harness-kit/project.verification.md
created_at: 2026-12-03
updated_at: 2026-12-04
batch_id: memory-hybrid-recall
worktree_id: wt-2026-12-03-memory-hybrid-recall
worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-03-memory-hybrid-recall
verdict: PASS
---

# 混合记忆检索集体测试

## 变更范围

Agent 和 WebUI 复用按需召回。词法路合并加权 FTS5 和有上限的字面匹配，新鲜度只调整 BM25。向量路对自然问句使用 0.40，关键词和短词默认使用 0.60。多词中文关键词的向量分落在 0.40 至 0.60 时，还须有一个完整查询词命中主体、谓词或标签。候选完成 SQLite 权威校验后再参加 RRF。两路按 ID 各计一次，`k=60`。技术记忆小标题和路径保存在原有 Markdown 正文中。

## 测试与静态检查

| 命令范围 | Exit | 结果 |
| --- | ---: | --- |
| `pytest -q -n 2 --dist loadfile tests/memory tests/agent/test_semantic_memory_tools.py tests/webui/test_semantic_memory_api.py tests/webui/test_semantic_memory_routes.py` | 0 | 1198 项通过，10 条警告 |
| 改动 Python 文件的 Ruff 与 `git diff --check` | 0 | 通过 |
| repository、store_adapter、semantic_recall、vector/store 类型检查 | 0 | 0 个错误 |
| WebUI memory_routes 单独类型检查 | 1 | 4 个既有错误 |
| Harness 检查 | 1 | 基线缺少 Cursor 的 ai-entry.mdc 和 cursor-subagent-routing.mdc |

较早一轮并行测试有后台 PyTorch 初始化警告。最终回归退出码为 0，真实模型对照在两个独立进程分别成功加载模型。

## 词法基线

27 条当前记录，Top 5。改前调用旧 `search_memories`，改后调用共享 `search_lexical_recall`。当前记录数据排除了过期历史，历史题的金标仍保留，改前和改后按同一口径计算。已查看过这些题并据此检查排序与误返回，数值按离线回归解读。

| 查询组 | Recall@5 | MRR@5 | Top 1 | 无答案误返回 |
| --- | ---: | ---: | ---: | ---: |
| 中文自然问句 | 40.4% → 61.5% | 38.1% → 63.5% | 9/26 → 16/26 | 1/6 → 0/6 |
| 配对关键词 | 78.8% → 84.6% | 84.6% → 92.3% | 21/26 → 24/26 | 2/6 → 1/6 |
| 短查询 | 81.3% → 100% | 87.5% → 100% | 7/8 → 8/8 | 0/4 → 0/4 |

改后平均 3.41 ms，P95 为 5.34 ms。剩余的关键词误返回是「用户 房租」。复现脚本和结果在 `.ai-runtime-artifacts/research/2026-12-03-memory-hybrid-recall-baseline.py` 和同名 JSON。

## 行为证据

- 词法命中优先比较完整短语所在字段和词覆盖。已有 BM25 分的候选在同组内用 `raw × (1 + 0.06 / (1 + days / 30))` 排序。临时库关闭新鲜度时，同分正文按 ID 排序。启用后，刚复核的条目排在 30 天前复核的条目前。主体和正文的强弱顺序在两次运行中都一致。
- 中文二字在 FTS 全词之外补召回正文子串。旧正文的多词查询可找回记录。路径、C#、C++、.NET、Go、CI 和带通配符的字面文本有回归用例。
- 候选截断之前按工作区、类型、有效期和替代状态检查。SQLite 按 ID 批量读取，只有当前可用的向量才获得名次。补查失败保留已命中的过滤结果。独立 Chroma 小库验证 metadata 过滤能排除其它工作区的高相似记录。
- 向量首位独占一路时公开分为 0.5，双路均在首位时为 1.0。WebUI 查询是只读。Agent 只记录实际返回条目的访问。
- WebUI 超过 200 字符时返回 400。共享入口及词法入口限制输入，安全复核确认初次审查的 P2 闭合。

## 真实向量首轮结果

在临时 SQLite 和 Chroma 1.5.9 上，用相同的本地 BAAI/bge-small-zh-v1.5 模型比较基线 4be0b1c8 与统一用 0.60 门槛的实现。两条业务入口在 104 道合成题返回一致。现行事实和历史同库存放，检索结果均无失效历史泄漏。

| 查询组 | Recall@5 | MRR@5 | Top 1 | 无答案误返回 |
| --- | ---: | ---: | ---: | ---: |
| 中文自然问句 | 88.5% → 78.8% | 82.5% → 84.6% | 19/26 → 21/26 | 6/6 → 1/6 |
| 配对关键词 | 92.3% → 92.3% | 91.7% → 98.1% | 22/26 → 25/26 | 6/6 → 2/6 |
| 短查询 | 87.5% → 100% | 87.5% → 91.7% | 7/8 → 7/8 | 4/4 → 0/4 |
| 首批独立问句 | 100% → 75.0% | 83.3% → 75.0% | 8/12 → 9/12 | 8/8 → 6/8 |

自然问句和独立问句触发 2 个百分点复核条件。样本 I09 的两条正确候选余弦分别是 0.590 和 0.436，字面未命中，统一门槛将两条都滤掉。根据首轮结果修改问句门槛，并用新样本复核。

## 真实向量终验

沿用相同模型和存储，重新比较基线与最终实现。自然问句门槛先锁定为 0.40，再运行另一批由独立 Agent 编写的 24 题。之后补充的多词中文关键词规则在定向用例和关键词组回归，独立自然问句同时重跑。Agent 和 WebUI 在两组共 108 题均一致，失效历史和越出工作区的记录没有进入结果。

| 查询组 | Recall@5 | MRR@5 | Top 1 | 无答案误返回 | P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 中文自然问句 | 88.5% → 88.5% | 82.5% → 92.3% | 19/26 → 23/26 | 6/6 → 5/6 | 36.8 → 26.0 ms |
| 配对关键词 | 92.3% → 94.2% | 91.7% → 96.2% | 22/26 → 24/26 | 6/6 → 3/6 | 38.1 → 21.3 ms |
| 短查询 | 87.5% → 100% | 87.5% → 91.7% | 7/8 → 7/8 | 4/4 → 0/4 | 33.4 → 31.0 ms |
| 新独立问句 | 95.8% → 95.8% | 100% → 100% | 12/12 → 12/12 | 12/12 → 12/12 | 48.5 → 24.8 ms |

开发组 Recall@5 从 100% 变为 83.3%，少命中一条「我叫什么名字」。该条余弦 0.358，低于 0.40，且词法未命中。正式对照组和锁定后构建的新独立问句保持原有召回水平。独立题中的无答案误返回未增加，仍是 12/12，表示这一组仍不足以把无关候选挡在返回结果之外。终验结果按实施计划的相对基线门槛通过。

真实对照的脚本、题集与逐题结果位于 `.ai-runtime-artifacts/research/2026-12-03-memory-hybrid-recall-wu04/`，交付结果为 `results-delivery.json`。

## 交付边界

稳定性因子由可信修订和独立确认计数决定。本批缺少此类可追溯计数，使用 `n=0`。旧向量索引走有界补查，落在全局候选窗口外的旧记录可能漏掉。字面补召回限制了待检查词数，带前导通配符的 LIKE 仍可能扫描工作区范围。全程使用临时数据库核对，正式记忆质量没有参与测量。
