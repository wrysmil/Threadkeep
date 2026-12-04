---
artifact: review
route: orchestration:dispatcher-workflow
review_type: security
created_at: 2026-12-04
status: completed
---

# 历史记忆字段回填安全审查

独立审查 Agent 只读复核了工作区改动。审查覆盖提示词注入、模型输出解析、
SQLite dry-run/backup/事务/并发、FTS 触发器、CLI 泄露和空库外部副作用。

## 审查发现

| 级别 | 发现 | 处理 |
| --- | --- | --- |
| P2 | `workspace_ids=None` 默认扫描全部工作区，非空库 dry-run 可能把跨工作区正文发送给模型。 | 默认只读当前工作区身份；跨工作区需显式 `--all-workspaces`，`--workspace-id` 保留显式指定。 |
| P2 | stale-write 只比较正文和目标字段，预览后修改 `type`、`tags`、`workspace_id` 或失效状态仍可能写回。 | 事务内重新比较全部模型输入字段，并用 `current_memory_sql` 重验有效性；`--include-inactive` 时明确放开失效判定。 |
| P2 | 备份与写事务不在同一锁窗口，并发写入会让备份落后于实时库。 | 先 `BEGIN IMMEDIATE`，在持有写锁后创建快照；测试证明备份期间第二个写连接无法更新。 |
| P2 | 旧库缺列、缺 FTS 表或触发器会抛原始 SQLite 错误。 | 只读候选路径预检必要列；写路径预检 FTS 表和三个触发器，缺失时输出受控迁移提示。 |
| P2 | `with sqlite3.Connection` 不关闭连接，Windows 可能遗留锁并掩盖备份错误。 | 只读与备份连接改用 `closing`；写连接显式关闭。备份目录默认 `0o700`，备份文件 `0o600`，并加入 `.gitignore`。 |
| P2 | LLM 分值可能为字符串或布尔。 | 解析边界只接受数值，布尔拒绝；0–1 范围单独校验。 |
| P3 | 模型输入只有行数上限。 | 后续加固：按单条和每批字符/字节预算跳过或截断。 |
| P3 | 主语可被语义污染。 | 后续加固：要求模型返回可逐字校验证据，增加通用词约束。 |
| P3 | dry-run 会向 provider 发送候选正文。 | CLI 输出明确发送数量；空库不导入 provider。后续可增加远程确认。 |

## 检查通过

- 工作区 ID 全部参数绑定，未发现 SQL 注入。
- 未发现密钥、Token 或正文日志输出。
- 空库路径在构造 provider 前返回，根库 dry-run 的 SHA-256 和修改时间未变化。
- 现代 schema 下 FTS UPDATE 触发器能同步新字段；`updated_at` 不变符合新鲜度语义。

## 结论

P2 全部闭合。P3 记录为后续加固，不阻塞本次本地空库场景。
