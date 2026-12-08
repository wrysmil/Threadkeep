# RAG 知识库文档更新：从「人工重建」到「内容级增量」

## 背景

改动前，Threadkeep 的知识库（`threadkeep/knowledge/`）只有三个更新入口：`service.add_file()`、`reindex_document(doc_id)`、`reindex_kb(kb_id)`。源文件在磁盘上被改了，系统是**感知不到**的——`source_mtime_ns` 字段只写不读，没有 watcher、没有轮询、没有变更流。用户必须手动 reindex。

即便手动 reindex，代价也是整篇重来：

| 现状 | 后果 |
| --- | --- |
| `chunk_id_for(doc_id, chunk_index)` 位置派生 | 中间插一段，后面所有块 id 全位移，增量无法成立 |
| `content_hash` 字段只存不读 | 有 diff 的原料却没有 diff 的逻辑 |
| `_write_vectors` 先 `delete_document` 再 upsert | 几十毫秒到几秒的**向量真空期**，检索抖动 |
| `_embedding_text` 拼 `title + heading_path + content` | 只改标题也全文重算 |
| `reindex_document` 不重算 hash | 与 storage spec §9.2 冲突 |
| `_recover_pending` 只在 `start()` 跑一次 | 进程被 kill 的文档要等下次重启才回收 |

## 设计决策

### 1. 块 id 改为内容派生

```python
chunk_id_for(doc_id, content, occurrence=0) -> f"chk_{sha256(key)[:16]}"
# key = f"{doc_id}:{content.strip()}"，同文块用 occurrence 去重
```

理由：**只改一段，只有那一段的 id 变**。这是增量能成立的地基——位置派生 id 在插入场景下必然全体位移。

### 2. 复用键用 `vector_hash` 而不是 `content_hash`

新增独立的 `document_chunks.vector_hash` 列（schema v5 → v6），存的是**向量文本摘要**的哈希（`title + heading_path + content`），不是裸内容哈希。

理由：如果拿 `content_hash` 当复用键，改一下文档标题，块内容哈希没变→判定「可复用」→但向量里烤着旧标题→**过期向量静默留在库里**。用 `vector_hash` 才能覆盖这个 case。

同时 `content_hash` 保持 `sha256(content)` 的语义不动（`test_chunk_ids_and_hashes_are_deterministic` 依赖它）。

### 3. 先写后删

`vector.upsert_document()` 改为：先写新/改动的块，再从 collection 里读出当前 id 集合，删掉 `keep` 之外的那些。删除走新增的 `delete_ids(ids)` 精确删，不再整篇 `delete_document`。

向量真空期从「整个文档的重建时长」降到「零」——任何时刻旧向量都在，除非该块确实被删。

### 4. 差分在「计划」阶段算完

`_plan_diff(document, records)` 一次返回 `(旧块行, 需重算下标, 需删除的旧 chunk id)`：

- `recompute`：`_vector_key(document, record)` 不在旧 `vector_hash` 集合里；
- `removed`：**同时**被 `content_hash` 和存活 `id` 双重过滤（见下方 bug 2）。

`_embed(recompute=...)` 在零变化时**完全不调用 embedder**（直接 `return [], "ok"`）。

### 5. 漂移扫描用轮询，不用 watchdog

`threadkeep/knowledge/watcher.py`，三级过滤，便宜的先跑：

1. `st_mtime_ns + st_size`（一次 stat）——任一不同才算「可疑」；
2. `sha256` 流式摘要——只有可疑文件才付这个代价；
3. 摘要与库里 `file_hash` 不同才算真漂移。

不用 watchdog / `ReadDirectoryChangesW` 的原因：Windows 上深目录会漏事件、网络盘与 WSL 挂载收不到、编辑器原子保存会拆成「删 + 建」两个事件还要防抖。轮询的上限由磁盘 IO 决定（几百篇全量 stat 是毫秒级），换来的是「一定扫得到」。

扫描器**只做发现**，发现后交给 `reindex_document`，真正重嵌入仍走既有 worker 队列——出问题也只是「没扫到」，不会把索引写坏。

### 6. 索引版本迁移自动化

`INDEX_VERSION` 升到 `norm1:tok2:chunk2`。版本一变，块级复用键（内容派生 id / `vector_hash`）对新算法而言既不可信也不可复用，**必须整库重索引**。

`repository.list_stale_ready_ids()` + 扫描器把 `index_version` 落后的 ready 文档报进 `DriftReport.stale`，service 自动重新排队。用户不用自己发现「怎么没生效」。

版本号单点定义在 `Ingestor.index_version`，repository 通过 `_default_index_version()` 延迟导入（避免循环依赖），不再有第二份写死的默认值——之前 `commit_chunks` 默认写 `chunk1`，导致每个新文档一出生就被判定 stale。

## 实施清单

| 文件 | 改动 |
| --- | --- |
| `threadkeep/knowledge/vector.py` | 新增 `delete_ids()`；`upsert_document` 先写后删（`_delete_missing`） |
| `threadkeep/knowledge/ingestor.py` | `chunk_id_for` 内容派生；`chunk_ids_for`；`_plan_diff`；`_embed(recompute=)`；`_write_vectors(removed_ids=)`；`_delete_vectors`；`_vector_hash_for`；`Ingestor.index_version` |
| `threadkeep/knowledge/repository.py` | `vector_hash` 列读写；`replace_questions(only_chunk_ids=)`；`update_source_stats()`；`update_source_fingerprint()`；`list_stale_ready_ids()` |
| `threadkeep/knowledge/database.py` | `SCHEMA_VERSION = "6"` + `_V6_STATEMENTS` |
| `threadkeep/knowledge/watcher.py` | **新增**：`DriftReport`、`scan_document()`、`DriftScanner` |
| `threadkeep/knowledge/service.py` | 扫描任务生命周期；`scan_source_drift()`；reindex 刷新指纹；迁移重排队 |

## 实施中发现的三个真实 bug

### bug 1：`update_source` 会把 `parse_status` 拉回 pending

reindex 时用 `repo.update_source()` 刷新指纹，它会顺手把状态写成 `pending`。之后 `mark_reindex_pending` 因状态不在 `('ready','failed')` 而返回 `False`，`reindex_document` 静默失败。

**修复**：新增 `update_source_stats()`，只更新指纹不碰状态。

### bug 2：全同文文档会把存活块的向量删掉

`_plan_diff` 的 `removed` 原本只比 `content_hash`。一个文档里如果有多块内容完全相同（重复段落、模板化日志），旧行会共享同一个 `content_hash`——而 `removed` 是按**行**枚举的，于是「某一行死了」会连带把**另一行仍然存活、同一个 id** 登记进删除列表，接着 `_delete_vectors` 把它的向量抹掉。下次检索这块就没了。

**修复**：`removed` 增加存活 id 过滤——`row.id not in keep_ids`。

### bug 3：索引版本默认值有第二份来源

`repository._DEFAULT_INDEX_VERSION = "norm1:tok1:chunk1"` 与 `ingestor.INDEX_VERSION = "norm1:tok2:chunk2"` 不一致，导致 `commit_chunks()` 落库的文档**一出生就地是 stale**，迁移扫描会把整个库反复重排。

**修复**：删掉重复常量，`commit_chunks(index_version=None)` 时解析到 `Ingestor.index_version`。

## 附带修复的既有测试

三个测试把历史版本字符串写死，每次 schema 迁移都会误报：

- `test_init_schema_is_idempotent`：`version == "3"` → `SCHEMA_VERSION`
- `test_schema_v3_creates_graph_tables`：`SCHEMA_VERSION == "3"` → `>= 3`（图表的门槛仍是 v3，但当前版本只会更高）
- `test_v2_database_upgrades_to_v3`、`test_commit_chunks_updates_document_summary`、`test_stats_summary_aggregates`：改为断言当前版本

## 不做的事

- **不引入 MQ**（Kafka/Redis Stream）。单机 asyncio.Queue + worker 已经够了；MQ 解决的是跨服务解耦与可回放，「秒级」来自事件驱动本身，跟 MQ 无关。
- **不做块级内外分层（parent-child）检索**。那是检索质量问题，跟更新机制是两件事。
- **不删 `source_mtime_ns`**。它现在是快路径的唯一依据，改成 0 视为「未知」→ 走哈希确认。
