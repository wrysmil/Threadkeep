# BM25 权重消融验证记录

日期：2026-12-04

## 改动范围

- `nanobot/memory/repository.py`
  - 提取 BM25 四列权重常量。
  - 生产 SQL 从常量生成 `bm25(...)` 表达式。
- `nanobot/memory/prompts.py`
  - 区分普通单段记忆、结构化技术记忆与经验类记忆的内容契约。
- `tests/memory/test_prompts.py`
  - 锁定普通主语规则与结构化 Markdown 例外。
- `tests/memory/test_fts_workspace_filter_plan.py`
  - 锁定动态 BM25 权重会进入生产 SQL。

## 定向测试

命令：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests\memory\test_prompts.py tests\memory\test_repository_bm25.py tests\memory\test_fts_workspace_filter_plan.py tests\memory\test_semantic_recall.py
```

结果：

```text
65 passed in 2.24s
```

## 静态检查

命令：

```powershell
.\.venv\Scripts\python.exe -m ruff check nanobot\memory\repository.py nanobot\memory\prompts.py tests\memory\test_prompts.py tests\memory\test_fts_workspace_filter_plan.py
git diff --check
```

结果：

```text
All checks passed!
```

`git diff --check` 无空白错误；仅出现既有文件的行尾转换提示。

## 边界

- 本轮没有运行完整全仓测试，结论只覆盖上述 65 个定向测试。
- 权重消融使用隔离临时库，没有接触真实 `memory/state.db`。
- 结论建立在 52 条合成事实、108 道题和当前 BGE 模型上，不代表所有真实语料。
- 历史记忆中缺失的 `subject` 没有自动回填；本轮修的是后续抽取契约和排序评测。
