# dsh-mnemon 记忆/自进化/回测能力拆解与迁移蓝图

- 目标仓库：`/Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon`（v0.5.56）
- 承接仓库：`/Users/mima0000/Documents/学习-001/rea-项目/Zhixu`（知序，分支 `feature/desktop-app`）
- 目的：把「自进化 + 复盘 + 沉淀 skill/记忆 + 回测」搬到知序，并与他现有的「可写入向量库的记忆能力」对齐
- 方法：REA 静态拓扑 + 逐文件源码取证（所有结论附 `file:line`）

---

## 0. 一句话结论

dsh-mnemon 的自进化**不是**训练，而是一条「回合结束 → 轨迹打分 → LLM 复盘 → 产出 skill 建议 + eval case → 生成草稿 → 配对回测 → 不比基线差才采纳」的闭环流水线；回测**不是** benchmark，而是同一批 case 上「当前版本 vs 草稿」的 LLM-judge 打分对比，唯一判据是**不更差（not-worse）**。记忆系统是「一次写入、三处投影」：JSON/DB 是唯一数据源，`USER.md`/`MEMORY.md` 与向量检索都只是**投影视图**，且带硬字符预算。这套设计可以整段搬到 Python，代价主要在「证据链 + 幂等 + 审计」这些脏活上。

---

## 1. REA 分析结果（拓扑层）

Node 版本坑：REA 要求 Node 22.x(>=22.23.4)/24.x(>=24.22.1)，本机 24.13.0 不满足；用 `node-v24.22.3-darwin-arm64` 解到 `/tmp/n24` 前置 PATH 后通过。

| 指标 | 值 |
| --- | --- |
| relevant / parsed files | 227 / 227 |
| AST nodes visited | 328,065 |
| findings | 5,829（parse_failures 0） |
| graph nodes / edges | 2,343 / 4,654（coverage partial） |
| node kinds | javascript-module 2053、asset 227、endpoint 60、storage 2 |
| semantic graph | 100,000 nodes（截断）/ 92,341 relations |
| confidence | derived（静态推断，非运行时验证） |

**结论**：REA 给的是「谁 import 谁、暴露了哪些端点/存储」的骨架，对「能力语义」没有帮助——本项目 60 个 endpoint 里没有任何一个叫 `backtest`，回测是 host 侧方法调用 + 工具注册，不在 HTTP 面上。所以下面全部以源码为准。

---

## 2. 记忆系统的三层 + 一个契约

| 层 | 落盘 | 每轮注入 | 预算 |
| --- | --- | --- | --- |
| 运行时记忆 | `runtime/memories.json` → 投影 `USER.md` / `MEMORY.md` | 全文（有界投影） | memory 10KB / user 4KB，条目 8KB，pinned 1536 字符 |
| 项目档案 | `.mnemon/documents/{active,archived}/*.md` + `index.json` | 只给标题+摘要 | 单篇 2MB、活跃总量 10MB |
| 记忆空间 | `data/<space>/mnemon.db`（或远端 provider） | 只给空间目录 | 无字节上限，列举 10 万条 |

核心契约（`src/core/contracts/view.ts`、`src/core/composition.ts`）：

- **Source 拥有数据**，Strategy 是**纯函数**，只产出「装配提案」，Core 校验后**冻结**成 View，Host 只负责把 View 渲染成有界文本 + 暴露受限工具。
- 这解释了为什么「每轮注入」能稳定在预算内：模型看到的永远是 View，不是数据库。
- 写操作必须带 **Grant**（可写授权），读取有字符预算，工具侧 `maxResults` ≤ 20。

---

## 3. 项目档案（Documents）

- 布局：`.mnemon/documents/{active,archived}/<slug>-<uuid8>.md` + `index.json` + `.index.lock`（`documents/src/controller.ts:211-217`）。
- 记录字段（`contracts.ts:3-27`）：`status/filename/relativePath/sourcePaths/revision/contentHash/sizeBytes/archivedAt/archiveSummary/memoryBodyIds`，同字段写进 md frontmatter。
- 状态机：**只有 `active → archived`**，归档后拒绝 update/delete，**没有 restore**（`controller.ts:263,441`）；恢复 = 读归档原文另建新文档。
- 容量：超限抛 `DocumentCapacityError` 并给 LRU 候选（`controller.ts:30-40,562-571`），host 循环归档再重试（`src/host/document-archive.ts:65-100`）。
- 原子写：lock 文件 `openSync('wx',0o600)`，5s 超时 / 20ms 重试 / 30s stale（`controller.ts:628-650`）；`.tmp`→rename；`revision = sha256(index)`。
- 检索：**纯词法**（NFKC + 小写 + 中文 bigram + 英文词长≥2，`search-tokens.ts:1-17`），整查询命中标题/描述/正文 +12/+7/+4，逐 token +4/+2/+1，门槛 `max(2, ceil(n/4))`。预算 16000 字符 / 20 条 / 4 次调用，每条正文 ≤2600。
- 归档冷引用：子代理写一条 Memory Space 记忆，正文固定含 `Document:` / `Cold path:` / `Content SHA-256:`（`document-archive.ts:154`），输出 schema 只有 `{summary,action,memoryBodyId}`。

> 迁移要点：这里「项目档案」= 带索引的 Markdown 知识库 + 容量驱动的 LRU 归档；归档动作**同时**产生一条向量可检索的冷引用。这正是用户说的「能提取到向量库」的那层。

---

## 4. 记忆空间、融合与多机

- space：`{id,name,description,active,dbPath,provider,...}`，本地库 `data/<id>/mnemon.db`，注册表 `data/.dsh-memory-bodies.json`（`plugins/dsh-mnemon-source-memory-spaces/src/contracts.ts:192-202`）。
- capability 是**静态声明**（search/browse/graph/remember/link/forget、`writeMode`、`deletionMode`），放置时按硬规则过滤（`provider-placement.ts:54-111`）。
- 检索：`source.recall` → 每个激活空间并行 `provider.search` → `applyRecallQualityPolicy`。`smart` 模式映射到 `recall --mode semantic`，**嵌入由 mnemon CLI 自己做**（`MNEMON_EMBED_ENDPOINT/MODEL/API_KEY/PROTOCOL`，默认 ollama + `nomic-embed-text`）。
- 融合用 **RRF**：`federatedScore = 1/(60 + providerRank)`（`service.ts:841-842`）；BM25 是另一条链路，只做提示词注入，不与向量加权混合。
- 融合召回质量策略 `strict-v1`：0.25/0.6 分档 high/medium/low，`score <= 0` 丢弃，medium ≤4 条、ranked 4、unknown 2（`recall-quality/policies.ts:27-66`）。
- **空间合并** `mergeSpaces()`（`service.ts:1461`）：无相似度门槛，全量搬运；边重映射后 `weight` 一律写 0.5；靠 CLI `import` 返回的 `imported/updated/skipped` 三元组之和等于搬入数才算 `complete`；**只有 complete 才把源库置 `active=false`**，永不物理删除（`:1509-1515`）。
- 多机同步走 git 分支 reconcile：提案 schema `{title,summary,action,operations:[runtime-add|runtime-replace|runtime-remove|document-archive]}`，`MAX_RECONCILE_OPERATIONS=40`，逐条串行、首条失败即 break（`src/host/reconcile.ts:5,20-45,341-377`），且必须人工 accept。

> 三个可直接抄的判断：**① 拿不到 committed 证据就报 `unknown`**（`service.ts:306-325`）；**② 数量对不上就不停用源库**（保可回退）；**③ 异步抽取型 provider 的 `skipped` 绝不当成功**。

---

## 5. 自进化 / 复盘（核心）

### 5.1 触发

`src/host/skill-evolution.ts`：

1. `agent.ctx.on('session/event')` 只认 `turn/end` → `turnEnded()`（:192）→ `captureTurn` → `state.window.add`。
2. `schedule()`（:205）：仅当 `window.score().score >= reviewThreshold` 才排期；`setTimeout(max(idleSeconds*1000, cooldown))`。
3. 到点复查 `agent.status !== 'idle'` + 总开关（:217），不满足则重新排期。

即：**回合只做「收轨迹 + 打分」，真正复盘发生在空闲窗口**，避免抢用户正在用的会话。

### 5.2 默认参数（`src/host/protocol/config.ts:262-283`）

| 参数 | 默认 | 含义 |
| --- | --- | --- |
| evolution | false | 总开关，默认关 |
| reviewThreshold | 5 | 轨迹分门槛 |
| idleSeconds / cooldownSeconds | 20 / 150 | 空闲等待 / 两次复盘最小间隔 |
| allowCreate / allowUpdate | true / true | 允许新建 / 修改 skill |
| autoBacktest / autoAdopt | true / **false** | 回测自动 / 采纳自动 |
| autoAdoptDailyLimit | 2 | 每日自动采纳上限（按本地时区） |
| draftMaxTokens / draftRetry | 32768 / 65536 | 草稿预算，翻倍重试一次 |
| minConfidence | 0.6 | 建议采纳置信门槛 |
| expiryDays / maxPendingPerSession | 7 / 5 | 建议过期 / 每会话积压上限 |
| casesPerRun | 8 | 单次回测 case 上限 |

常量：`ACTIVITY_REVIEWS=50`、`MAX_CONSECUTIVE_FAILURES=3`、`CASE_ATTEMPTS=2`、`BACKTEST_CONCURRENCY=2`、草稿 deadline 15min、回测 deadline 45min、`backtestJobs` 上限 16。

### 5.3 复盘产出（结构化，非自由文本）

`src/host/skill-review.ts:84-125`：

```
{ outcome: 'suggest' | 'nothing',
  summary,
  annotations: [{ step, signal, note }],
  suggestions: [{ skillName, action: 'create'|'update', summary, rationale,
                  confidence, signals, steps }],
  cases: [{ skillName, title, prompt, checks: [{ text, must }], steps }] }
```

关键设计：**复盘同时产出「知识」（suggestion）和「考卷」（case）**。没有 case 的建议基本不可验证，这是它和普通「总结一下」的分水岭。

失败处理：复盘抛错时把轨迹窗口**回滚**（:327-340）并记 `outcome:'error'`，不丢数据。

### 5.4 从建议到草稿

`writeDraft()`（:429）：`skillDraftPrompt` + `SKILL_DRAFT_SCHEMA`，写 `draft-record` 时带 `expectedBaseHash`（乐观并发）与 `expectedDraft`，冲突由 `retryingSource` 对 "revision conflict" 重试 4 次（:55）。新建 skill 时 `newSkillRoot()` 决定落到 `user-dsh` 还是 `project-dsh` 并校验可写。

---

## 6. 回测：从「考卷」到判定

### 6.1 数据结构（`plugins/dsh-mnemon-source-skills/src/contracts.ts:255-275,321-338`）

```ts
interface EvalCheck { id: string; text: string; must: boolean }
interface EvalCase {
  id: string; skillName: string; title: string; prompt: string
  context?: string; requiresVision?: boolean
  checks: EvalCheck[]
  origin: { kind: 'review'|'trajectory'|'manual'; ... }
  enabled: boolean
}
interface BacktestRun { score; passRate; results; casesHash; target; status; ... }
```

### 6.2 执行与评分

- `backtest()`（`skill-evolution.ts:508`）：读 enabled 且 ≤`casesPerRun` 的 case → 校验 `expectedCasesHash` → 后台跑（并发 2）→ `run-progress` 逐条落盘 → `run-finish`。
- `runCase()`（:599）：**executor** 用 `SKILL_EXECUTOR_PERSONA`（明写 "in a simulation… no tools"，`skill-review.ts:349`）产出 steps/answer → **judge** 用 `SKILL_JUDGE_PERSONA` 按 checks 打分 → `gradeCase`。
- `gradeCase`（`skill-review.ts:413`）：must 权重 2、普通 1，`score = 通过权重/总权重`，**全部 must 通过才 verdict=pass**；每题 2 次尝试；`fullyGraded` 要求 checks 索引完整对齐，否则记 `unmeasured`（vision 题直接 unmeasured）。

**这是全仓最大的现实约束**：回测不真跑工具，是「模拟执行 + LLM 判卷」。好处是零副作用、可并行、便宜；坏处是测不出「工具调用真的失败了」这类问题。

### 6.3 自动采纳（配对回归闸门）

`src/host/skill-auto-adoption.ts` + `plugins/dsh-mnemon-source-skills/src/auto-adoption.ts:7-42`：

1. `enqueue`（队列 16，超限 `queue-full`）；`allowed()` 要求 evolution && autoAdopt && autoBacktest && create/update 允许。
2. `run()`：先 `auto-adoption-reserve` 扣每日额度（per 时区）→ 校验 case 非空、无 requiresVision、checks 非空 → **固定 `casesHash`** → 最多 3 次 attempt：
   - draft → `unchanged()` 三重校验（draft hash / suggestion 状态 / cases hash）
   - baseline 回测（update 时 target=current）→ candidate 回测（target=draft）
   - `run-link` 关联两 run → 250ms 轮询等结束（46min deadline）→ 比对
3. 判定：要求同 provider/model/reasoningEffort、两 run 都 completed、casesHash 相同、case 集合一致、每条 fullyGraded 且**重算分一致**；`worse = 任一 case 掉分 或 基线通过的 check 在草稿里失败` → `regressed`；否则 `not-worse` → 采纳。
4. 退化则把「基线分 / 草稿分 / 逐 case 对比（截断 8000 字符）」当 guidance 让模型重写，3 次仍退化就停在草稿。
5. 全程写 `auto-adoption-record` 审计（stage + reason 枚举）。

`skillCaseSignature`（`auto-adoption.ts:3`）把 case 关键字段排序后 sha256，保证回测期间输入不可变——**这是整套机制里最值得抄的一行**。

### 6.4 缺口（诚实结论）

- 没有独立 benchmark 框架：无 eval CLI、无 golden 数据集、无跨 skill 聚合指标。
- 无确定性断言（expect 式）、无真实工具执行、无离线 fixture、无绝对阈值、无基线趋势报告。
- 全部账本压在单个 `state/review-ledger.json`（`src/host/review-ledger.ts:8-13`，限 200 条 / 4000 字符）。

---

## 7. 与「向量库记忆」的对应关系

用户关心的映射：

| dsh-mnemon | 本质 | 对到知序 |
| --- | --- | --- |
| 运行时记忆（JSON → MD 投影） | 高频热记忆 + 有界注入 | `MemoryStore` + `MEMORY.md`/`USER.md` |
| 项目档案（md + index） | 长文知识，检索后整段注入 | 现有 `nanobot/memory/` 的记忆条目 + 文档表 |
| 记忆空间（mnemon.db / 远端） | 向量/图检索后端 | 现有 `nanobot/memory/vector/` + `vector_sync_state` |
| 归档冷引用 | 归档时写一条可检索摘要 | 归档动作同步写 `memories` 一条 |
| RRF + strict-v1 分档 | 融合排序 | 检索层 rerank 策略 |

也就是说：**dsh-mnemon 的三层，在知序里可以收敛成一套「memories 表 + 向量索引 + 文档表」，用同一套预算/档位策略对外投影**，不需要再造三个存储。

---

## 8. 迁移到知序（Python）的蓝图

### 8.1 模块划分（新增，尽量不动现有 dream 链路）

```
nanobot/evolution/
  __init__.py
  trajectory.py     # 轨迹窗口：回合采集、打分、幂等 watermark
  review.py         # 复盘：prompt + schema 校验 + 建议/考卷落库
  cases.py          # EvalCase / EvalCheck 模型 + 签名(signature) + 存储
  backtest.py       # 回测执行：并发、attempt、grade、run 生命周期
  adoption.py       # 配对比较 + 采纳闸门 + 每日额度
  grader.py         # must 权重 2 / 普通 1，全 must 通过才 pass
  ledger.py         # 审计账本（append-only）
```

### 8.2 表（接在 `nanobot/memory/database.py` 现有 `_SCHEMA_STATEMENTS` 后）

```sql
CREATE TABLE IF NOT EXISTS evolution_trajectories (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL, turn_index INTEGER NOT NULL,
  started_at TEXT NOT NULL, ended_at TEXT, score REAL NOT NULL DEFAULT 0,
  steps_json TEXT NOT NULL, review_state TEXT NOT NULL DEFAULT 'pending',
  UNIQUE(session_id, turn_index)
);
CREATE TABLE IF NOT EXISTS evolution_runs (         -- 对应 BacktestRun
  id TEXT PRIMARY KEY, kind TEXT NOT NULL,          -- review|draft|backtest|adoption
  skill TEXT, target TEXT, status TEXT NOT NULL,
  score REAL, pass_rate REAL, cases_hash TEXT, results_json TEXT,
  created_at TEXT NOT NULL, finished_at TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS evolution_cases (
  id TEXT PRIMARY KEY, skill TEXT NOT NULL, title TEXT NOT NULL,
  prompt TEXT NOT NULL, context TEXT, requires_vision INTEGER NOT NULL DEFAULT 0,
  checks_json TEXT NOT NULL, origin TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  signature TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evolution_suggestions (
  id TEXT PRIMARY KEY, session_id TEXT, skill TEXT NOT NULL,
  action TEXT NOT NULL, summary TEXT, rationale TEXT, confidence REAL,
  status TEXT NOT NULL DEFAULT 'open',  -- open|drafted|adopted|expired|rejected
  expires_at TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS evolution_drafts (
  id TEXT PRIMARY KEY, suggestion_id TEXT, skill TEXT, content TEXT,
  base_hash TEXT, draft_hash TEXT, status TEXT NOT NULL DEFAULT 'draft'
);
CREATE TABLE IF NOT EXISTS evolution_adoptions (    -- 审计 + 每日额度
  id TEXT PRIMARY KEY, draft_id TEXT, decision TEXT NOT NULL,
  reason TEXT, base_score REAL, cand_score REAL, detail_json TEXT,
  created_at TEXT NOT NULL
);
```

### 8.3 接线点（知序现状）

- **回合采集**：`nanobot/agent/loop.py` 每轮结束处（现有 session/event 分发点）调 `trajectory.capture_turn()`；与 `MemoryStore.compact_history` / `read_unprocessed_history`（`nanobot/agent/memory.py:475,479`）共用同一个 cursor 语义，避免两套水位线打架。
- **复用 dream 的审计习惯**：`begin_dream_run`/`end_dream_run`（`memory.py:150,159`）+ `memory_dream_runs` 表的写法直接照搬给 `evolution_runs`。
- **复盘调度**：不要每轮同步跑。落一个 asyncio task：`turn_end` 只写窗口 + 打分，`idle >= idle_seconds` 且 `cooldown` 满足才启动 review；用 `asyncio.Lock` 保证单会话单复盘。
- **建议/考卷落库**：review 输出先过 Pydantic 校验 + `min_confidence` 过滤 + `max_pending_per_session` 截断，再写 `evolution_suggestions` / `evolution_cases`。
- **草稿与采纳**：草稿写到 `.ai-runtime-artifacts/` 或 skills 目录的临时区，`base_hash` 用文件 sha256；采纳才落正式 skill。
- **回测**：复用现有 LLM 调用层（provider 抽象），并发 2、每题 2 次尝试、`fullyGraded` 校验；case 输入签名固定后中途拒绝变更。

### 8.4 建议的实施顺序（每步可独立验收）

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| P1 | 轨迹采集 + 打分 + 表结构（默认全关） | 开关关闭时零行为变化；开时只落 `evolution_trajectories` |
| P2 | 复盘产出建议 + 考卷（不生成草稿） | 连续 5 个真实会话能产出 ≥1 条带 checks 的 case，人工可读 |
| P3 | 草稿生成 + 手动触发回测 | `evolution_runs` 有 baseline/candidate 两条记录，分数可重算 |
| P4 | 配对比较闸门（只报告，不采纳） | `regressed` 能真实复现（把 must 断言改坏即触发） |
| P5 | 自动采纳 + 每日额度 + 到期清理 | 额度耗尽不再触发；过期建议不被采纳 |

### 8.5 比 dsh-mnemon 值得改的四处

1. **加确定性断言**：checks 支持 `kind: 'assert' | 'judge'`，assert 走真执行（跑工具/比对输出），judge 才调模型。这是它最大的缺口。
2. **加绝对阈值**：除了 not-worse，再加 `cand_score >= min_absolute`（如 0.8），避免「一起烂但不更烂」。
3. **账本换表**：不要单 JSON 200 条上限，落 SQLite（上面表结构），支持按 skill 聚合趋势。
4. **归档可逆**：Documents 的 `active → archived` 单向是硬伤，知序应允许 `archived → active`（带 revision 冲突检测）。

---

## 9. 风险清单

- 复盘用 LLM 会产生**幻觉建议**：必须强制「无 case 不建议采纳」，且 case 的 checks 要能被人工审。
- 模拟执行测不出工具失败：对强依赖工具的能力，回测结论要标注 `simulated`，不能当验收证据。
- 自动采纳默认关（`autoAdopt=false`）是正确默认，迁移时别把它打开当卖点。
- 知序已有 dream/consolidate 链路，新增 evolution 必须与 `vector_sync_state`、`memory_consolidate_runs` 的写入顺序协调，否则会出现「记忆已固化但轨迹未复盘」的时序空洞。
