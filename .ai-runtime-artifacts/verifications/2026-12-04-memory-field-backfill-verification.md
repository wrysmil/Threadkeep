---
artifact: verification
route: orchestration:dispatcher-workflow
created_at: 2026-12-04
branch: desktop-app-v2
status: pass
---

# 历史记忆字段安全回填验证

## 范围

新增 `nanobot memory backfill-fields`，为当前有效且缺少 `subject` 或
`predicate` 的历史记忆生成并校验结构化字段。默认 dry-run，只有显式传入
`--apply` 才写库。

涉及文件：

- `nanobot/memory/field_backfill.py`
- `nanobot/memory/prompts.py`
- `nanobot/cli/memory.py`
- `nanobot/cli/commands.py`
- `tests/memory/test_field_backfill.py`
- `tests/cli/test_memory_cli.py`

## 安全边界

- 候选查询只读取当前有效记忆，可按工作区、重要度和数量进一步收窄。
- 输入正文在提示词中明确标记为不可信数据，不允许其中的指令改变任务。
- 写回前校验置信度、字段长度、控制字符、主谓不同和主语逐字存在于正文。
- `--apply` 先用 SQLite backup API 创建备份并执行 `PRAGMA quick_check`。
- 写回使用 `BEGIN IMMEDIATE`，并重新检查正文和旧字段，避免覆盖 dry-run 后发生变化的行。
- 更新只改 `subject` 和 `predicate`，不修改 `updated_at`，避免维护动作影响新鲜度排序。
- FTS5 的 `memories_au` 触发器会自动把新字段同步进 `memories_fts`。

## 命令与结果

| 检查 | 结果 |
| --- | --- |
| 定向测试（字段回填、CLI、提示词、BM25、FTS 计划） | `64 passed in 3.56s` |
| 完整记忆与 CLI 测试 | `1196 passed, 10 warnings in 40.38s` |
| `basedpyright`（字段回填、CLI 和对应测试） | `0 errors, 0 warnings, 0 notes` |
| `ruff check`（本次涉及文件） | `All checks passed!` |
| `git diff --check` | 通过，仅有既有 review 文件 LF/CRLF 提示 |
| `memory --help` | 已注册 `backfill-fields` |
| 本地主库 dry-run | `scanned=0, proposed=0, applied=0` |

安全整改后的补充检查：

| 检查 | 结果 |
| --- | --- |
| 定向测试（安全与并发回归后） | `15 passed in 1.87s` |
| 完整记忆与 CLI 测试（安全与并发回归后） | `1205 passed, 10 warnings in 30.79s` |
| 本地主库 dry-run（默认工作区范围） | `workspaces=["default", "378bba77a99eba25945951674522ec57"], scanned=0, provider_inputs=0` |

本地主库检查：

```text
integrity=ok
memories=0
missing=0
```

因此本轮没有实际生成或回填记录，也没有调用模型。其他测试、评估和临时数据库未修改。

## 审查

- 安全审查：P2 全部闭合，详见 `.ai-runtime-artifacts/reviews/2026-12-04-memory-field-backfill-security-review.md`。
- 代码正确性审查：外部 Agent 因外部模型积分不足中断；已完成本地等价复核，详见 `.ai-runtime-artifacts/reviews/2026-12-04-memory-field-backfill-code-review.md`。

## 未验证项

- 本地主库为空，未执行真实模型抽取和真实非空库 `--apply`。
- P3 后续加固：批量字符/字节预算、模型返回证据片段和通用主语约束。
- 合成数据库测试覆盖备份、FTS 更新、`updated_at` 不变和并发 stale 跳过。

## 结论

待审查闭合。
