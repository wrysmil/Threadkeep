---
artifact: research
route: roles.web-investigator
skills:
  - source-driven-development
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
source:
  - nanobot/memory/{database,models,repository,writer,decay,lifecycle}.py
  - nanobot/memory/retrieval/**
  - nanobot/agent/tools/{memory_search,memory_admin,runtime_memory}.py
  - nanobot/webui/{memory_api,memory_routes,settings_routes,ws_http}.py
  - webui/src/components/settings/memory/**
  - docs/memory.md, docs/memory-refactor/P1-memory-tools-and-dream.md
created_at: 2026-12-03
status: complete
---

# 语义记忆与目标架构的结合分析

> 结论先行：知序的语义记忆已经是一套自洽的单库系统（`memories` 单表 + 写决策表 + 两通道 RRF 检索），
> **能力比 Mnemon 强在去重与衰减，弱在「关系」与「工具命名」**。五工具收敛只需新增一张边表，
> 其余四个都能包现有函数。真正的风险不在实现，而在三处：**改名会静默打断已存的 Agent 档案**、
> **`forget` 与现有 `dry_run+confirm_token` 安全契约冲突**、**`episodes` 下线有外键与评测双重耦合**。

## 一、现状事实（来源：三路只读调研 + 本仓代码）

### 1.1 存储

| 表 | 用途 | 关键点 |
| --- | --- | --- |
| `memories` | 跨会话事实/偏好/规则 | 唯一事实表；`superseded_by→memories(id)`、`source_episode_id→episodes(id)` 两个自/外键 |
| `episodes` | 任务情节摘要 | `linked_memory_ids` 是 JSON 反查索引 |
| `scratchpad` | 每工作区单行工作状态 | 主键 `(user_id, workspace_id)` |
| `runtime_memory` | 本轮新增的热记忆 | 阶段 1 已完成 |
| `memories_fts` | FTS5 外部内容索引 | `tokenize='unicode61'`，中文整句成一个 token |

`_SCHEMA_VERSION = "4"`（`nanobot/memory/database.py:21`）。**全库没有任何边/关系表**。

两处历史包袱：`scope` / `scope_owner` 实际恒为 `global` / `''`（`models.py:67-68`、`extractor.py:2537-2549`），
真正的可见性只由 `workspace_id` 集合决定（`repository.py:172-186`）；`agent_id` 全仓无写入方。

### 1.2 写入与生命周期

单决策点：`extractor._write_extraction` → `writer.apply_memory_changes`（`writer.py:119-165`，分支表 `:173-236`）→ `repository`。
已有能力（P1 明确要求复用，不要重写）：`_find_exact_duplicate`、`_active_same_attribute`、`_apply_explicit_update`、
`_forget`、`_with_superseded_chain`、`_record_evidence`。

衰减是线性公式 `effective = importance − decay_rate × days`，低于 `0.15` 置 `expires_at` 软归档；
`PREFERENCE`/`RULE` 与 `importance ≥ 0.9` 豁免（`decay.py:53-61,98-109`）。
`MEMORY.md` / `USER.md` 都是派生视图，注入侧不读文件（`lifecycle.py:1-13`）。

### 1.3 检索

`RetrievalEngine` 双通道 RRF：语义路 = FTS5 bm25 ∪ ChromaDB 向量，按名次融合（`engine.py:311-331,358`）；
情节路走 `channels/episodes.py`。**模式枚举只有 `relevance` / `time`**（`engine.py:300-303`），
没有 Mnemon 的 `smart/keyword/basic`。中文无分词，零命中时回落 `LIKE` + 四字窗口（`repository.py:1099-1132`）。
**没有关联遍历能力**：去重键仅 `(kind, record_id)`（`candidate.py:47-49`）。

### 1.4 删除（重要）

`memory_api.delete_memory` → `repository.delete_memory` 是 **`DELETE FROM memories` 硬删除，无软删、无恢复入口**
（`memory_api.py:807`、`repository.py:272`）。`superseded_by` 只服务盘账去重，与用户删除无关。

### 1.5 工具现状

| 工具 | 命名风格 | 门控 | 返回 |
| --- | --- | --- | --- |
| `memory_search` | 名词在前 | **只看 `retrieval_engine` 是否存在**，不看 `memory_enabled` | markdown |
| `add_memory` | **动词在前（唯一例外）** | `memory_write_enabled` | 中文状态文本 |
| `memory_delete` | 名词在前 | 同上 | 预览 + `confirm_token` |
| `memory_stats` | 名词在前 | 同上 | 文本统计 |
| `consolidate_memory` | 动词在前 | 同上 | 文本摘要 |
| `runtime_memory` | 名词在前 | `runtime_memory_write_enabled` | **JSON receipt**（全仓唯一结构化返回） |

两条注册路径：主 Agent 走 `ToolLoader` 的 pkgutil 自动发现；Dream 走 `build_memory_admin_tools` 显式构造。
`add_memory` 作为工具名还和 `repository.add_memory` 函数同名，属命名歧义。

### 1.6 管理面

`MemoryRelationView` 的力导向图**是假的**：后端没有边数据，前端按 `tags` 计数与共现推导（`MemoryRelationView.tsx:33-72`）。
`force-graph.tsx` 已支持 `directed`（箭头）与 `weight`，做真正的 `link` 时渲染层可直接复用。

评测（`evaluation/memory/zhixu_adapter.py`、`worker_bridge.py`）**不依赖工具名，也不 import `MemoryType`**，
只直接依赖 `memories` / `episodes` 两张表 → 改名对评测零影响，改表结构则必须同步。

## 二、与目标四层的映射

| 目标层 | 知序对应物 | 状态 |
| --- | --- | --- |
| 用户画像 USER.md | `runtime_memory` where `target='user'` | 已完成 |
| 工作记忆 MEMORY.md | `runtime_memory` where `target='memory'`（按工作区 + 分支） | 已完成 |
| 项目文档 Documents | `ProjectDocumentsView` + `project_document_store` | 阶段 2 进行中 |
| 长期记忆 Memory Spaces | **`memories` 单表** | 本文件分析对象 |

关键判断：**知序不需要 Memory Space 那种「多 provider / 多空间」抽象**。本地单库 + `workspace_id` 隔离已经够用，
强行引入 `memoryBodyId` 只会多一层空转。因此五工具里的 `memoryBodyIds` 参数应当**以 `workspace` 语义替代**，而不是照抄。

## 三、工具改名方案

### 3.1 命名

统一 `memory_*` 前缀，与仓库既有的 `knowledge_search` / `knowledge_read` / `document_*` 一致：

| 旧名 | 新名 | 说明 |
| --- | --- | --- |
| `memory_search` | `memory_recall` | 语义召回，增加 `mode`、`limit` |
| `add_memory` | `memory_remember` | 写入并过写决策表 |
| `memory_delete` | `memory_forget` | 语义收敛，安全契约见 3.3 |
| — | `memory_related` | 新增，需边表 |
| — | `memory_link` | 新增，需边表 |
| `memory_stats` | 保留 | 本地运维能力，Mnemon 无对应 |
| `consolidate_memory` | 保留 | 本地运维能力，Mnemon 无对应 |

### 3.2 兼容策略（必须有）

Agent 档案把**工具名字符串**存在配置里，改名会让已存档案静默失效、且不报错。
因此：**旧名保留一个版本作为 alias**，在 `ToolLoader` 注册时同时注册旧名并标注 deprecated，
在 release note 写明弃用窗口。这同时避免 prompt 缓存整体失效。

### 3.3 `forget` 的安全契约冲突（需拍板）

| | Mnemon | 知序现状 |
| --- | --- | --- |
| 定位方式 | 精确 id | 按 `query` 检索后批删 |
| 确认 | 无（依赖 provider 的软删） | `dry_run` → `confirm_token`，模型不得跳过 |
| 删除强度 | provider 软删 | **硬删，不可恢复** |

三种方案：
1. **按 id + 仍要 token**（推荐）：`memory_forget({ id, confirm_token? })`，首次不带 token 只返回预览与 token。
   既满足「按 id 精确遗忘」，又不拆掉现有安全闸门。
2. 照抄 Mnemon 直删：实现简单，但把一道已有的闸门拆掉，且知序是硬删、无法回滚。
3. 改成软删（写 `expires_at`）：最安全，但要处理「遗忘」与「自然衰减归档」的语义区分，且管理页要能看见已遗忘项。

## 四、五工具的落地差距

| 工具 | 复用 | 缺口 |
| --- | --- | --- |
| `memory_recall` | `engine.search_hits`（`engine.py:178-221`） | 只回 markdown；`retrieve_with_ids` 已存在但未暴露；无 `mode`/`limit` |
| `memory_remember` | `writer.apply_memory_changes` | `importance` 是 0–1 float（Mnemon 1–5 int）；`tags`/`entities` 列存在但工具不暴露 |
| `memory_forget` | `writer._forget`（软）/ `repository.delete_memory`（硬） | 见 3.3 |
| `memory_related` | **无** | 需边表 + 遍历函数 |
| `memory_link` | **无** | 需边表 + 类型 + 权重 |

边表设计可直接照 `knowledge/database.py:254-266` 的 `graph_relations(source, target, relation, weight)` 形态，
但**不能跨库复用**（它以 `kb_id` 为外键）。新增表需递增 `_SCHEMA_VERSION` 到 `"5"` 并在 `init_schema` 编译迁移。

`mode` 参数映射（不新造概念）：`smart → relevance`（RRF 双通道）、`keyword → FTS5 only`、`basic → LIKE 回退`。

## 五、`episodes` 下线的影响（阶段 3 的核心风险）

**结论：不建议直接删表。** 三重耦合：

1. **外键**：`memories.source_episode_id → episodes(id)` 且 `PRAGMA foreign_keys=ON`，删表会失败或留下悬空引用。
2. **检索**：`retrieval/channels/episodes.py` 是召回的一条通道，删掉直接降低召回率。
3. **评测**：`zhixu_adapter.py:215` 声明 `episodes=supported`，`worker_bridge.py` 用 `MEMORY.md` 做派生断言。

引用面：后端 24 个文件、测试 30 个文件、前端 9 个文件。

建议路径：**先停止写入与展示，保留表与只读能力**（管理页去掉「对话片段」页签、抽取链路停止产 episode），
观察一个版本后再决定物理删除。这样即使评测需要，也能用历史数据回放。

## 六、已拍板的决定（2026-12-03）

| 事项 | 决定 | 影响 |
| --- | --- | --- |
| 记忆总开关 | **固定常开，不提供关闭入口** | `memory_enabled` 默认 `True`，设置接口拒绝关闭；页面开关改为状态标记。读侧门控不对称问题随之消失 |
| `forget` 语义 | **按 id 删除，但仍需 token** | 保留 `dry_run → confirm_token` 闸门；`memory_forget({ id })` 首次只回预览与 token |
| `episodes` | **彻底下线** | 需先解外键、摘检索通道、改评测能力声明，见下 |
| `memory_link` 双向 | 待确认（见第七节说明） | — |

### episodes 彻底下线的执行前置

用户要求彻底下线（而非停写保留）。按现有结构，必须按序处理，否则会失败或留悬空引用：

1. **解外键**：`memories.source_episode_id → episodes(id)` 且 `PRAGMA foreign_keys = ON`。
   删表前要么重建 `memories`（SQLite 改外键需重建表），要么置空该列后再删。
2. **摘检索通道**：`retrieval/channels/episodes.py`、`engine.py` 的 episodes 分支。
3. **改评测声明**：`zhixu_adapter.py` 的 `episodes=supported` 与相关读写。
4. **清管理面**：`memory_api` 的 4 个 episode payload、`settings_routes` 的 4 条路由、
   `ws_http` 的 2 条 mutation、前端 `EpisodeListView` 与 `MemorySection` 的页签。
5. **清抽取链路**：`extractor.py` 的 episode 产出、`database.py` 的建表与索引。

引用面：后端 24 个文件、测试 30 个文件、前端 9 个文件。建议单独一期做，不和改名混在一起。

## 七、分期建议

| 期 | 内容 | 风险 |
| --- | --- | --- |
| A | 改名 + alias + 修读侧门控不对称 + `mode`/`limit` | 低，纯 API 层 |
| B | 边表 + `memory_related` + `memory_link` + 关系视图换成真边 | 中，需 schema 迁移 |
| C | `forget` 语义收敛 + 软删（若选方案 3） | 中，涉及管理页 |
| D | `episodes` 停写 → 观察 → 下线 | 高，等 A–C 稳定后单独做 |

## Next

建议先做 A 期（改名 + 门控修复），它不依赖任何 schema 变更，且能立刻让工具名与 `runtime_memory`、`document_*` 对齐。
B 期需要你确认边表的语义后再动。
