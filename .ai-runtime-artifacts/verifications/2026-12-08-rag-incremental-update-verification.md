# 验证：RAG 知识库增量更新

对应方案：[`2026-12-08-rag-incremental-update-spec.md`](../specs/2026-12-08-rag-incremental-update-spec.md)

## 环境

- 分支：`feature/desktop-app-v2-threadkeep`，HEAD `8b6bda01`
- Windows，Python 3.13，`uv run --no-sync`
- 命令：`uv run --no-sync pytest tests/knowledge -q`

## 回归结论：零回归

| | failed | passed | skipped |
| --- | --- | --- | --- |
| 基线（`git stash` 全部改动） | 11 | 506 | 17 |
| 改动后 | 8 | 526 | 17 |

- **基线失败的 11 个里有 3 个现在通过**：都是把写死的历史 schema 版本字符串改成当前版本（依 schema 迁移而失效的既有测试，见 spec「附带修复的既有测试」）。
- **剩余 8 个全是 POSIX 专属断言**，Windows 上无法通过，与本次改动无关：

```
tests/knowledge/storage/test_extract_lines.py::test_text_normalization_and_lines   # CRLF 规范化
tests/knowledge/storage/test_files.py::test_is_within_rejects_symlink_escape       # 符号链接需权限
tests/knowledge/storage/test_files.py::test_tmp_file_is_private_at_fsync_time[copy] # 0600 权限位
tests/knowledge/storage/test_files.py::test_tmp_file_is_private_at_fsync_time[write]
tests/knowledge/storage/test_files.py::test_parent_directories_are_0700            # 0700 权限位
tests/knowledge/storage/test_files.py::test_copy_parent_directories_are_0700
tests/knowledge/test_service.py::test_default_paths_stay_under_knowledge_dir       # 同上
tests/knowledge/test_service.py::test_upload_is_managed_under_uploads_dir          # 同上
```

- 新增测试 **20 个**全部通过（`test_ingestor.py` 11 个 + `test_service.py` 9 个）。

### 全仓交叉验证

```
uv run --no-sync pytest tests -q --ignore=tests/subagent_executions --ignore=tests/trajectory
```

| | failed | passed | skipped |
| --- | --- | --- | --- |
| 基线（stash 全部改动） | 99 | 10703 | 112 |
| 改动后 | 97 | 10722 | 112 |

失败数下降 2、通过数增加 19，**零回归**。剩余 97 个失败是仓库存量问题（webui / memory / utils 等），与知识库无关；抽查 `tests/memory/test_vector_stats_api.py`、`tests/memory/vector/test_model_hub.py` 两个，单独运行时均通过，属于测试顺序敏感。

## 静态检查

```
uv run --no-sync ruff check threadkeep/knowledge tests/knowledge   → All checks passed!
uv run --no-sync basedpyright threadkeep/knowledge/{ingestor,watcher,repository,service,vector,database}.py
                                                                   → 0 errors, 0 warnings, 0 notes
```

`basedpyright threadkeep/knowledge`（整个包）仍有 32 个存量错误，全在 `graph/service.py`、`preview.py`、`tokenizer.py`、`trace.py` 等未触及文件；本次改动的 6 个文件是干净的。

## 行为验证（脚本实测，非断言）

### 增量复用确实生效

4 节文档 append 到 5 节，一次 reindex：

```
chunks=5 reused=3 recompute=2 removed=1
```

前 3 块 id 原样保留；第 4 块因末段长度 637→639 被重切而换 id；第 5 块为新增。**只重算了 2 块，不是 5 块。**

同文文档（`("正文测试内容。" * 90) * 3`，被窗口切成 3 块内容相同的块）再索引时：`reused` 覆盖全部同文块，不重算。

### 内容零变化不碰 embedder

`test_unchanged_reindex_skips_embedding_entirely`：`embedder.calls` 不变，`vector.upserts` 保持 1 次，`vector.deleted_ids == []`。

### 先写后删

`test_reindex_writes_vectors_before_deleting`：换成完全不同的内容后，`vector.deletes == []`（不再整篇删除），旧 id 走 `delete_ids` 精确删。

### 漂移扫描三级过滤

- `test_scan_detects_content_change`：指纹一致时走快路径返回 `None`；改文件后返回 `"changed"`；
- `test_scan_touch_only_is_unchanged_and_refreshes`：只 touch 不改内容 → `changed == []`，指纹回写，`parse_status` 仍是 `ready`；
- `test_scan_reports_missing_source`：源文件删掉 → `"missing"`；
- `test_scan_source_drift_requeues_changed_documents`：内容变了 → 自动重新排队为 `pending`；
- `test_scanner_interval_and_disable`：`scan_interval` / `scan_enabled` 生效。

### 索引版本迁移

- `test_scan_requeues_documents_on_old_index_version`：把 `index_version` 改成 `legacy:chunk1` → 扫描报进 `report.stale` 并重新排队；
- `test_stale_documents_are_listed_and_limited`：`list_stale_ready_ids()` 按版本筛选、按 `limit` 截断，当前版本不计入。

## 测试夹具的经验（避免后来者重踩）

切块器常量 `_FRAGMENT_CHARS = 80`、`_MERGE_RATIO = 1.5`（`threadkeep/knowledge/chunker.py:15-16`）让夹具很容易失控：

- 不带标点/标题的长串正文会被 `_cut` 硬切，产生海量重叠碎片；
- 纯换行分段在 `paragraph_mode="blank_line"` 下会被空白归并吃掉；
- 稳定成块的夹具：`"## {tag}{i:02d}\n" + "正文测试内容。" * 90`，用 `"\n\n"` 连接 → 每节稳定 1 块（实测 3/4/5 节 → 3/4/5 块）；
- 同文块夹具：`("正文测试内容。" * 90) * N`（不带标题）→ 被窗口切成内容相同的多块。

因此断言应针对**引擎保证**（中间块复用、只重算少量、丢弃的旧 id 才进删除列表），不要假设「追加一节恰好 +1 块」——文档末段变长会让最后一块重切，这是既定行为，不是 bug。

## 已知未覆盖面

- 全仓 `pytest tests` 有两个既有收集错误，与本次改动无关（重复测试模块名）：
  `test_repository.py` 同时存在于 `tests/evaluation/knowledge/` 与 `tests/subagent_executions/`；
  `test_store.py` 同时存在于 `tests/pairing/` 与 `tests/trajectory/`。
  单独跑这两个文件通过（16 passed），全仓跑时 pytest 因 `__file__` 不匹配而收集失败。需要给其中一个改名或加 `__init__.py`，不在本次范围。上表全仓对比即用 `--ignore` 排除这两个目录后测得。
- 扫描器只覆盖 `ready` 文档。`failed` 文档由既有重试管处理，`pending`/`processing` 本来就要重跑。
- `source_mtime_ns = 0`（迁移前的旧数据）视为「未知」，每次扫描都会走哈希确认，直到底层刷新一次指纹。
