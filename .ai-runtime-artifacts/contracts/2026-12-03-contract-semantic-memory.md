---
artifact: contract
route: skills.stage-load
created_at: 2026-12-03
---

# 记忆空间接口契约

沿用现有认证 HTTP 读取和 WebSocket 写入。Python 业务函数共用同一本地 MemoryDatabase。管理页 workspace 采用现有列表返回的 workspace key，Agent 作用域由会话解析，参数只能收窄。

- `GET /api/settings/memory/semantic/recall?q=…&mode=smart|keyword|basic&type=…&workspace=…&limit=10` 返回 `{items: (MemoryPayload & {relevance: number})[], total: number, query: string, mode: string}`。`limit` 为 1–50，空或无效参数为 400。
- `GET /api/settings/memory/semantic/graph?workspace=…` 返回 `{items: MemoryPayload[], edges: {source_id: string, target_id: string, relation: string, weight: number}[], total: number, workspace_options: MemoryWorkspace[]}`。默认最多展示 100 个当前有效节点，边的两端都须在返回的节点集合中，按提供的工作区过滤。
- `GET /api/settings/memory/semantic/related?id=…&workspace=…` 返回 `{items, edges, total}`，items 为相邻记忆，edges 保留真实方向。不可见端点返回 404。
- `GET /api/settings/memory/semantic/entities?workspace=…&entity=…` 返回 `{entities: {name: string, count: number}[], items: MemoryPayload[]}`。entity 可省略，省略则 items 为空；名称来自 `metadata.entities` 和结构化 `subject`，按 NFKC 和大小写折叠后的名称聚合。
- 手动存入、编辑、忘记复用 `settings.memory.create/update/delete` 对应现有契约。图谱首版从 Agent 工具写入有向关系，页面可查看。
- Agent 的 `memory_link` 参数 `source_id,target_id,relation?,weight?`，默认 `related`、`1`，禁止自环；`memory_related` 参数 `id,limit?`。调用方提供工作区可见集合，写边至少源端点属于当前可写工作区。
- Agent 的 `memory_recall` 参数 `query,mode?,limit?,type?`，结构化结果含 `id,content,type,workspace_id,relevance`。旧 `memory_search` 保留原格式。`memory_remember` 复用旧工具的写入口和能力门控。`memory_forget` 参数 `id,confirm_token?`，两步精确处理。
