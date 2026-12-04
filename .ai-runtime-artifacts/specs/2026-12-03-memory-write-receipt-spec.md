---
artifact: spec
route: superpowers:brainstorming
skills:
  - brainstorming
  - source-driven-development
skills_evidence:
  - harness-kit/.agents/skills/brainstorming/SKILL.md
  - C:/Users/Huangqh/.codex/plugins/cache/agent-skills/agent-skills/0.6.19/skills/source-driven-development/SKILL.md
source:
  - 用户本轮需求（对照截图中的「本回合记忆」回执）
  - .ai-runtime-artifacts/specs/2026-12-02-runtime-memory-spec.md
  - nanobot/agent/tools/runtime_memory.py
  - nanobot/agent/tools/memory_admin.py
  - nanobot/utils/progress_events.py
  - nanobot/webui/session_workbench.py
  - webui/src/components/workbench/workbench-context.tsx
  - webui/src/components/thread/activity/generic-tool-model.ts
created_at: 2026-12-03
status: draft
approved: false
---

# 记忆写入回执：回合底部展示与工作台补全

用户希望在对话框里看到「这次会话写入了什么记忆」，形态参考截图中的「本回合记忆 · 写入 1」。当前知序只在工作台里展示一部分长期记忆，回合结束没有任何记忆回执。本方案补齐展示层，不改变记忆的抽取与写入决策。技术栈见[本页登记](../stack/2026-12-03-memory-write-receipt-stack.md)。

这同时补上[运行时记忆总方案](2026-12-02-runtime-memory-spec.md)第四阶段里「核对每条实际写入回执」的展示半边。

## 现状与缺口

1. **工作台有记忆页签，但只覆盖长期记忆。** `session_workbench_payload` 只按 `provenance.session_id` 反查 `memories` 表，`runtime_memory`（每轮常驻的画像与工作规则）和 `scratchpad` 完全不出现。前端其实已经支持 `kind: "working"` 与「已持久化 / 尚未持久化」两种状态，但后端从未填过。[快照组装](../../nanobot/webui/session_workbench.py#L232) · [前端渲染](../../webui/src/components/workbench/workbench-context.tsx#L6)

2. **回合结束没有记忆回执。** 对话流里记忆写入只表现为一条普通工具调用行，且 `runtime_memory`、`add_memory`、`memory_space_remember` 这些写工具没有被归类，会落到默认分支显示成「已完成 runtime_memory」这样的英文原词。检索类工具才有专属文案。[工具家族判定](../../webui/src/components/thread/activity/generic-tool-model.ts#L78)

3. **没有任何「结束会话」入口。** 后端有 `/api/sessions/{key}/end` 与会话结束 flush 消费者，但 WebUI 没有触发点，所以不存在「会话结束底部」这个既有位置。回执只能挂在回合结束处。

4. **写入结果其实已经到前端。** 工具结束后，`build_tool_event_finish_payloads` 会把 `name`、`arguments`、`result`、`phase` 一起下发，并且整条 `tool_events` 会随 transcript 持久化，刷新后仍可重建。这意味着回执可以做成纯展示能力，不需要新造事件。[结束负载](../../nanobot/utils/progress_events.py#L116) · [transcript 合并](../../nanobot/webui/transcript.py#L2419)

   补充两点已验证的细节：hook 读取的 `context.tool_results` 是执行器返回的原始结果，未经 `normalize_tool_result` 替换，所以 `ToolResult.receipt` 会保留；但超过 `max_tool_result_chars` 的结果会被转存成引用字符串，只对模型消息生效、不影响 hook。记忆回执本身很短，正常不会触发转存，方案仍按「缺失即降级」兜底。[结果收集](../../nanobot/agent/tools/execution.py#L141) · [转存阈值](../../nanobot/agent/context_governance.py#L775)

## 方案对比

| 方案 | 做法 | 优点 | 代价 |
| --- | --- | --- | --- |
| A. 纯前端解析 | 在 `tool_events.result` 上按工具名解析文本 | 零后端改动；历史会话也能显示 | `add_memory` 只返回一句中文，拿不到「新增/更新/未变」和记忆 ID；文案一改就坏 |
| B. 结构化回执随 `tool_events` 下发（推荐） | 给 `ToolResult` 加可选 `receipt` 字段，由记忆写工具填充，`build_tool_event_finish_payloads` 原样带出 | 数据准确、可挂 ID、与历史 transcript 同一通道；模型看到的工具文本完全不变 | 需要改工具层与一处投影，约 3 个后端文件 |
| C. 独立 `memory_receipt` 事件 + `turn_end` 汇总 | 新事件类型，前端单独订阅 | 语义最清晰 | 要改事件契约、transcript 回放与 WebSocket 白名单，改动面最大；历史会话仍需回填 |

选 B。原因是：回执需要「写入几条、哪一层、成功还是被跳过」这类结构化字段，纯文本解析撑不住；而 A 方案在历史数据上也不比 B 更可靠。C 属于过度设计，现有 `tool_events` 已经是逐工具的权威记录。

## 设计

### 1. 回执数据模型

`ToolResult` 是 `str` 子类，已有 `is_error` 附加属性，加一个可选 `receipt` 不会影响模型看到的文本，也不会影响 session 里存的 tool 消息。[ToolResult](../../nanobot/agent/tools/base.py#L144)

```python
@dataclass(frozen=True)
class MemoryReceipt:
    layer: Literal["runtime", "semantic", "document"]
    action: str          # add / replace / remove / create / update / archive / link
    status: Literal["written", "unchanged", "skipped", "failed"]
    summary: str         # 供界面直接显示的内容摘要
    target: str | None = None      # runtime 的 user / memory
    memory_id: str | None = None
    workspace_id: str | None = None
```

写入点各自填充：

- `runtime_memory`：直接复用 `apply_runtime_mutation` 的回执，`added` / `replaced` / `removed` 字段已经是规范化正文，`entry.id` 是稳定 ID。[回执字段](../../nanobot/memory/runtime.py#L324)
- `add_memory` / `memory_space_remember`：`apply_memory_changes` 的 `WriterResult` 已经有 `outcomes[].kind` 与 `memory_ids`，映射成 `added → written`、`updated → written`、`unchanged → unchanged`、`suppressed → skipped`、其他 → `failed`。[写入结果](../../nanobot/memory/writer.py#L107) · [现有文案](../../nanobot/agent/tools/memory_admin.py#L390)
- `memory_delete` / `memory_space_forget`：已删除条数即 `written`，预览态不算写入。
- `document_create` / `document_manage`：工具已经返回服务层的 JSON 回执，直接解析即可，不需要再包一层。[项目文档返回形态](../../nanobot/agent/tools/project_documents.py#L96)

`build_tool_event_finish_payloads` 增加一行「有 `receipt` 就带上 `receipt`」，与 `files` / `embeds` 同级。历史记录没有该字段时保持原样，前端按方案 A 做降级，不影响旧会话。

### 2. 回合底部回执条

挂在活动区块下方、`ThinkingReasoningShell` 之外，因此折叠活动明细时回执仍可见，形态与截图一致：

```
已用时 36 秒
────────────────────────
[图标] 本回合记忆  写入 1        ⌄
       [运行时记忆更新]  知序 Zhixu 项目的创始人是「黄启华」。
```

- 位置：`ThreadMessages` 的 activity 分支里，紧跟 `<AgentActivityCluster>`，复用 `unit.messages`，不改活动集群内部逻辑。[挂载点](../../webui/src/components/thread/ThreadMessages.tsx#L370)
- 聚合：纯函数 `buildMemoryReceipts(messages)` 按 `turnId` 分组、按 `call_id` 去重，只收记忆相关工具。
- 计数规则：`written` 计入「写入 N」；`unchanged` / `skipped` / `failed` 单独用小字标注（「1 条已存在」「1 条未写入」），不与写入混算，避免虚报。
- 空态：本回合没有记忆写入就整条不渲染，不占位。
- 展开：默认收起，点击展开逐条 chip；每个 chip 显示分层徽章 + 动作 + 摘要，失败项用 destructive 色并展示原因。
- 旧数据降级：`receipt` 缺失时，按工具名识别、从 `arguments.content` / `result` 前缀（「已记住」「未写入」「这条已经在记忆库里了」）推断状态；无法判定时只显示条目、不计入计数。
- 历史回放：因为 `tool_events` 已落 transcript，刷新后回执条自然重建，不需要额外请求。

### 3. 工具行文案修正

在 `generic-tool-model.ts` 里把写类工具纳入记忆家族并补中文：

- `runtime_memory` → 「运行时记忆」，动作按 `add/replace/remove` 显示「新增/替换/删除」。
- `add_memory`、`memory_space_remember` → 「保存记忆」。
- `memory_delete`、`memory_space_forget` → 「遗忘记忆」。
- `document_create`、`document_manage` → 「项目文档」。

这样即使不看回执条，单条工具行也不会再出现英文原词。

### 4. 工作台补全运行时记忆

工作台「记忆」页签从「只读本会话产出的长期记忆」扩成三类，仍按会话作用域过滤：

| 类别 | 来源 | 展示 |
| --- | --- | --- |
| 长期记忆 | `memories` 按 `provenance.session_id` 反查（现状） | 现有卡片，不变 |
| 运行时记忆 | `runtime_memory` 中 `target=user`（全局画像）+ `target=memory`（本工作区工作规则） | 新增卡片，`kind: "working"`、`persisted: true`，带重要度与分支范围 |
| 本回合回执 | 前端 `tool_events` 聚合 | 页签计数徽标用「本回合写入 N」，点开定位到对应卡片 |

后端在 `session_workbench_payload` 里新增一段运行时记忆读取：用 `session_memory_workspace_id(session)` 得到工作区键，经 `memory_visibility_ids` 取可见集合，再用 `project_runtime_memory` 按当前分支投影。分支解析沿用 `_current_git_branch` 的缓存口径，解析失败按「无分支限制」处理。[工作区口径](../../nanobot/memory/provenance.py#L145) · [分支投影](../../nanobot/memory/runtime.py#L233)

注意两点边界：

- 只读投影，不新建存储、不写日志、不改修订号。
- 运行时报文可能超出条数预算，按 `created_at` 逆序截断并附带「还有 N 条」提示，不静默丢。

## 影响面

| 文件 | 改动 |
| --- | --- |
| `nanobot/agent/tools/base.py` | `ToolResult` 增加可选 `receipt` |
| `nanobot/agent/tools/runtime_memory.py`、`memory_admin.py`、`project_documents.py` | 写成功/失败时填充回执 |
| `nanobot/utils/progress_events.py` | 结束负载透传 `receipt` |
| `nanobot/webui/session_workbench.py` | 快照增加运行时记忆 |
| `webui/src/lib/memory-receipts.ts`（新增） | 聚合与降级解析 |
| `webui/src/components/thread/MemoryReceiptBar.tsx`（新增） | 回执条 |
| `webui/src/components/thread/ThreadMessages.tsx` | 挂载回执条 |
| `webui/src/components/thread/activity/generic-tool-model.ts` | 写类工具文案 |
| `webui/src/components/workbench/*` | 运行时记忆卡片与计数 |

不改：记忆抽取、写入决策、`turn_end` 协议、会话结束端点。

## 验收

1. 让 Agent 写一条运行时记忆（`runtime_memory add`），回合底部出现「本回合记忆 · 写入 1」，展开可见该正文，刷新页面后仍在。
2. 让 Agent 保存一条长期记忆（`memory_space_remember`），回执标记为「语义记忆」，与运行时记忆分开计数。
3. 重复保存同一条内容，回执显示「已存在」而非计入写入。
4. 写入被容量拒绝或匹配歧义时，回执显示失败原因，计数为 0。
5. 同一回合多次写入不同层，回执条合计正确、展开列表按时间排序、`call_id` 去重。
6. 工作台「记忆」页签同时出现本会话长期记忆与运行时记忆，画像与工作规则分区正确，工作区隔离不串。
7. 打开历史会话（无 `receipt` 字段的旧 transcript）不报错，能按降级规则显示或安静隐藏。
8. 关闭记忆总开关后，不出现回执条，工作台运行时记忆为空且不报错。

验证命令：`pytest tests/ -k "memory" -v`、`cd webui && bun run test`、`cd webui && bun run build`、`ruff check nanobot/`、`uv run --no-sync basedpyright`。

## 风险

- **工具文本不能变。** 回执只走附加字段，禁止把 `add_memory` 的自然语言返回改成 JSON，否则会影响模型行为与历史对比。
- **历史 transcript 体积。** `receipt` 只带摘要与 ID，不复制完整正文之外的字段；正文过长时截断到 120 字再下发。
- **子 Agent 写入。** 子 Agent 的工具事件会挂到父回合；聚合时按 `turnId` 归并，避免重复计数。
- **工作台扫描成本。** 运行时记忆是 `target + workspace_id` 的索引查询，量级远小于 `memories`，不引入新开销。

## Next

- 确认方案无误 → 说「写计划」或「制定实施计划」
- 变更范围小、无需计划 → 说「直接实现」或「直接做」
- 需要调整方案 → 直接说修改意见
