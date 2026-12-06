# 记忆审查纳入主动盘账 + 变更留痕通知 — 设计规格

- 日期：2026-12-06
- 分支：feature/desktop-app-v2-threadkeep
- 状态：一期、二期均已实现（2026-12-06）
- 相关：`.ai-runtime-artifacts/specs/2026-12-06-backend-hot-restart-spec.md`、记忆二期/盘账 P2（`threadkeep/memory/decay.py`）

## 一、背景与现状

项目里做记忆「合并 / 去除 / 归档」的是 **每日盘账 `memory_consolidate`**（`threadkeep/memory/decay.py` 的 `run_consolidation` / `run_consolidation_for_all_workspaces`），每天 03:00 由 cron system job 触发（`threadkeep/cli/gateway_runtime.py`），零 LLM、按规则跑：

- **哈希去重合并**：内容完全一致的重复行 → 保留 importance 最高的一条（canonical），其余 `superseded_by` 指向它（`_supersede_row`）。
- **语义近重复合并**（向量可用时，best-effort）：同一事实不同措辞 → 同样 `superseded_by`。
- **留存衰减**：按 `last_accessed_at` 算 `effective_importance`。
- **归档（不物理删除）**：到期 + 未复核 + `effective < archive_threshold` → 拨 `expires_at` 到当前（`_archive_row`），召回/注入/投影立即消失，数据保留、可 `restore_archived`。
- **复核排期**：到期未复核计 `review_due`。
- 每次跑写一行审计 `memory_consolidate_runs`（只有计数：processed/merged/decayed/archived/review_due，无逐条明细）。

**缺口（本次要补）**
1. 盘账目前**只能靠每日 job**，聊天页 `/审查记忆` 只做「复核排期确认」，不能触发合并/去除/归档。
2. 盘账跑完**只打日志**，没有任何面向用户的「动了哪些记忆」通知；`memory_consolidate_runs` 只有计数，无法「有迹可循」。
3. 手动删除 `delete_memory`（`repository.py` / `memory_api.py` / `memory_admin.py`）是**裸 DELETE，无审计痕迹**。

## 二、目标（用户确认口径）

1. **盘账触发 = 自动 job + 手动命令都要**：保留每日 03:00 自动 job；`/审查记忆` 增加可手动触发一次完整盘账的能力。
2. **不物理删除**：合并走 `superseded_by`（可追溯/可恢复），归档走 `expires_at`（可 `restore`）。盘账绝不 `DELETE`。
3. **变更留痕 + 通知**：记忆被合并 / 归档 / 删除时，产生一条可读、可追溯的变更记录，并推送到用户聊天，做到「她动了什么，有迹可循」。
4. 保持只读巡检能力不变（默认 `/审查记忆` 仍只读，不擅自动库）。

## 三、数据模型变更

### 3.1 新表 `memory_change_log`（逐条变更流水）

```sql
CREATE TABLE IF NOT EXISTS memory_change_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT    NOT NULL,
    run_id       TEXT    NOT NULL DEFAULT '',   -- 关联 memory_consolidate_runs.run_id；手动删除时为空
    action       TEXT    NOT NULL,               -- 'merge' | 'archive' | 'delete'
    memory_id    TEXT    NOT NULL,               -- 被处理的条目
    canonical_id TEXT    NOT NULL DEFAULT '',    -- merge 时的保留目标
    summary      TEXT    NOT NULL DEFAULT '',    -- 内容摘要（<=160 字）
    detail       TEXT    NOT NULL DEFAULT '',    -- JSON：similarity / effective / reason / type 等
    source       TEXT    NOT NULL DEFAULT '',    -- 'cron' | 'manual_cmd' | 'manual_delete' | 'tool_delete'
    created_at   TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_change_log_scope ON memory_change_log(workspace_id, created_at DESC);
```

- 通过 `database.py` 的 `ensure_schema` 建表；老库用 `PRAGMA table_info` 缺失列 `ALTER TABLE ADD COLUMN`（与现有 `memory_consolidate_runs` 迁移同法）。
- 每次盘账在 dedup/archive 各变更点写一行；手动删除也写一行（`action='delete'`，`source='manual_delete'`）。

### 3.2 复用既有 preview

`merged_preview` / `archived_preview` 已含逐条摘要（canonical + duplicate_ids + content[:120] + similarity；归档含 id/content/importance/effective/type）。新增 `memory_change_log` 时直接由这些 preview 派生，**不重复计算**。注意 preview 受 `_PREVIEW_LIMIT=50` 封顶——变更流水按真实变更逐条写（不封顶），preview 仅用于通知展示摘要。

## 四、执行链路改造

### 4.1 `run_consolidation` 增加变更留痕

- 在 `_dedup_pass` / `_semantic_dedup_pass` / 归档循环里，每确认真实变更（非 dry_run）时写 `memory_change_log` 一行（封装 `_log_change(conn, ...)`）。
- `dry_run=True` 不写 change_log（预演不落库），只在 report 里返回 preview。
- `ConsolidationReport` 增加可选字段 `changes: list[dict]`（本次变更摘要，供通知渲染用；与 preview 相近但统一 action 维度）。

### 4.2 `/审查记忆` 命令升级

现有两种用法保留：
- `/审查记忆` → 只读巡检（现状不变）。
- `/审查记忆 同意` → 批量复核到期条目（现状不变）。

新增：
- `/审查记忆 盘账` → 对当前工作区**真跑一次** `run_consolidation(trigger="manual_cmd")`，回执 output 用 `report.summary()`（处理/合并/衰减/待复核/归档）+ 若有关联变更，附「本次变更」摘要清单（前 N 条）。
- `/审查记忆 盘账 预演`（或 `dry-run`）→ `dry_run=True`，只回执「将合并/将归档」preview，不动库。

命令路由仍 `side_channel`（不进 LLM）。回执文案中文、结构清晰。

### 4.3 手动删除补审计 + 通知

- `delete_memory`（`repository.py` 的 `_repo_delete_memory` 调用点）之前，先读整条 memory 写一条 `memory_change_log(action='delete', source=... )`。放在 `memory_api.delete_memory` 与 `memory_admin` 工具删除路径的公共层，避免两处各写。
- 推荐在 `repository.delete_memory` 旁加 `delete_memory_logged(conn, memory_id, *, source, workspace_id)`，或在 `memory_api`/`memory_admin` 各自写前记一条（`source` 区分 `manual_delete` / `tool_delete`）。

## 五、通知机制

### 5.1 通知产生点

- **盘账后（自动 job）**：`gateway_runtime.py` 的 `on_cron_job` 里 `memory_consolidate` 分支，跑完若 `report` 有非零变更（merged/archived 或 changes 非空），拼一条中文摘要，投递到用户目标聊天。
- **盘账后（手动命令）**：命令回执本身就是通知（聊天页直接可见），不额外推送。
- **手动删除**：删除动作发生在聊天/工具调用中，由该轮回复或工具结果呈现；change_log 保证页面可查。

### 5.2 投递通道

复用现有 `_deliver_to_channel`（publish outbound）+ `_pick_heartbeat_target()`（`channel=='cli'` 直接跳过）逻辑，与 heartbeat 一致：仅当存在可投递目标时推送，否则只落 change_log（页面可查）。通知与 heartbeat 一样走 `_HEARTBEAT_PREAMBLE` 式前缀，标注为「记忆盘账」。

通知文案示例：
```
记忆盘账完成（自动 03:00）
处理 42 条：合并 3 条、衰减 5 条、待复核 6 条、归档 2 条。
本次变更（可在「设置 → 记忆 → 审查」查看明细）：
- 合并：把 2 条重复的「…」并入 1 条
- 归档：2 条长期未用且已到期（可恢复）
```

## 六、审计页面（记忆页「审查」视图）

在记忆页 `#/memory` 新增「审查」tab（与 运行时记忆 / 项目文档 / 长期信息 并列），含：
- 顶部统计卡：总 / 活跃 / 已归档 / 到期 / 上次盘账时间。
- 「到期待复核」列表 + 单条「确认通过」/ 顶部「全部确认」（复用已有 `memory-review`）。
- 「已归档」列表 + 「恢复」（复用已有 `memory-restore`）。
- 「最近变更」流水：读 `memory_change_log`（分页/封顶），每条展示 action / 摘要 / 时间 / 来源。
- 「立即盘账」按钮（可选）→ 可对接后端一个手动盘账 API（或先只读展示，参数后续）。

> 说明：审计页是体验层，优先级低于 4/5（命令升级与通知留痕）。可在 spec 确认后分两期：一期 4+5（能力），二期 6（页面）。

## 七、后端 API 补充（供页面用）

- 新增只读：`memory_changes`（GET/WS action）→ 读 `memory_change_log`，按 workspace + 分页 + action 过滤。
- 可选新增：`memory_consolidate`（手动触发盘账，支持 dry_run）。若一期只做命令不做页面按钮，可暂不加。

## 八、测试与验证

- 单测（`tests/memory/`）：
  - 盘账产生 merge/archive 时，`memory_change_log` 有对应行；`dry_run` 不写。
  - `/审查记忆 盘账` 真跑并回执摘要；`预演` 不动库。
  - 手动删除写 `action='delete'` 流水。
- 实跑验证（`.ai-runtime-artifacts/verifications/`）：
  - mock 一份含重复/到期/长期未用的记忆库，跑 `run_consolidation`，核对 change_log 与 notification 文案；再用 `/审查记忆 盘账` 在聊天页实测。
- 前端：`bun run build` 通过；页面「审查」tab 截图。

## 九、不做 / 边界

- 盘账不物理删除记忆（硬约束）。
- 不改变现有 `memory_consolidate_runs` 计数口径，只新增明细表与页面/通知。
- 通知只在有投递目标时推送；没有目标（如纯 CLI）只落 change_log，页面可查——符合「有迹可循」。

## 十、分期建议

- **一期（能力闭环）**：3.1 新表 + 4.1/4.2/4.3（盘账留痕、`/审查记忆 盘账`、删除审计）+ 5（通知）。
- **二期（体验）**：6 独立「审查」页 + 7 的 `memory_changes` 只读 API。

确认后我按一期先落代码与测试，再出二期页面。

## 十一、实现状态（2026-12-06）

### 一期（能力闭环）— 已完成
- `memory_change_log` 表 + `memory/database.py` 建表与迁移。
- `decay.py`：`_log_change` 在 hash-merge / semantic-merge / archive 三个真实变更点写流水，`ConsolidationReport.changes` 汇总供通知；`dry_run` 不落库。
- `repository.log_memory_deleted` + `memory_api.delete_memory` / `memory_admin._apply_delete` 删除前写 `delete` 流水。
- `/审查记忆 盘账` / `/审查记忆 盘账 预演` 子命令（保留原只读与「同意」）。
- `gateway_runtime.on_cron_job` 的 `memory_consolidate` 分支：有真实变更且非 dry_run 时经 `_notify_consolidation` 推送到用户聊天，无目标只留流水。
- `memory-changes` 只读 API（`memory_api.list_memory_changes` + 路由 + gateway_services 接线）。

### 二期（体验）— 已完成
- `webui/src/lib/api.ts`：`listMemoryChanges` + 类型（`MemoryChangeRecord` / `MemoryChangesResult` / `MemoryChangeAction`）。
- `MemoryAuditView.tsx`：统计卡（总/活跃/已归档/待复核）+ 到期待复核列表（单条确认/全部确认）+ 已归档可恢复列表 + 最近变更流水。
- `MemorySection.tsx`：新增第 4 个 tab「审查与变更」（`MemoryTab`/`MEMORY_TABS`/渲染/i18n `settings.memory.tabAudit`，zh-CN/zh-TW/en）。
- 单测 `memory-audit-view.test.tsx`（3 用例）通过。

### 验证
- 后端：`tests/memory/test_decay.py`、`tests/command/test_builtin_review_memory.py`、`tests/webui/test_memory_api.py` 共 71 passed；改动文件 ruff 全绿。
- 前端：`memory-audit-view.test.tsx` 3 passed；`bun run build` 通过；tsc 无新增错误（基线 133 → 130）。
- 浏览器实跑（gateway 重启后）：`/审查记忆 盘账 预演`、`/审查记忆 盘账`、记忆页「审查与变更」tab 均正常，截图见 `2026-12-06-audit-screens/06..10-*.png`。
- 已知既有无关失败：`test_session_list_index`（后端）、`i18n`(fr 等多语缺 settings.memory key)、`memory-presentation`(semantic 视图连 127.0.0.1:3000 超时)、`appearance-boot`——均经 git stash 验证为改动前既有。
