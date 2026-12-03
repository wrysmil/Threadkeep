---
artifact: implementation-plan
route: superpowers:writing-plans
skills:
  - writing-plans
  - verification-before-completion
skills_evidence:
  - ~/.agents/skills/writing-plans/SKILL.md
  - ~/.agents/skills/verification-before-completion/SKILL.md
source:
  - .ai-runtime-artifacts/specs/2026-12-02-runtime-memory-spec.md
  - .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-plan.md
  - nanobot/agent/loop.py
  - nanobot/webui/gateway_services.py
  - nanobot/webui/settings_routes.py
  - nanobot/webui/ws_http.py
  - webui/src/components/settings/memory/MemorySection.tsx
  - webui/src/lib/api.ts
dispatch: .ai-runtime-artifacts/plans/2026-12-03-project-documents-dispatch.md
created_at: 2026-12-03
status: approved
approved: true
---

# 第二阶段「项目文档」实施计划

> 用户已确认「开始执行吧，并行执行」和「你直接在本分支开发就好了」。文件归属与集成顺序见[执行图](2026-12-03-project-documents-dispatch.md)。每项先写回归测试并确认预期失败，再实现、复跑和审阅差异。

**目标**　在「记忆中心 → 项目文档」按工作区新建、查找、阅读、编辑和归档 Markdown。主 Agent 通过 `document_search`、`document_create`、`document_manage` 操作同一份数据。每轮最多执行一次有效文档查询，搜索结果只返回匹配片段、定位信息和归档状态。

**架构**　独立 Markdown 文件保存正文，项目文档 SQLite 目录库维护元数据、版本和文件引用。Agent 与 WebUI 共用工作区目录和文档服务。WebUI 通过认证 HTTP 读取，通过认证 WebSocket 写入。

**技术栈**　仓库现有的 Python 3.11+、SQLite、pytest、React 18、TypeScript、Vite、Vitest 和 Streamdown。沿用现有依赖。[第一阶段规格](../specs/2026-12-02-runtime-memory-spec.md#交付顺序) · [技术栈](../stack/2026-12-02-agent-memory-stack.md)

## 1. 交付边界与基线

- 每份文档归属一个已登记项目。无项目、项目已移除或身份解析失败时，三个 Agent 工具都返回 `PROJECT_REQUIRED`。这类会话的聊天照常工作。
- 管理页可查看归档全文。Agent 默认查活跃文档，知道归档文档 ID 时可以显式查该条，结果仍只含匹配片段。归档后正文可读，编辑入口关闭。第二阶段使用本地手动归档，自动淘汰、冷索引和空闲审查归第四阶段。
- 第一阶段画像和工作规则、现有语义记忆与会话历史继续走原入口。项目文档按需查询，跳过系统提示词自动注入。记忆总开关关闭时停用三个 Agent 工具，认证管理页仍可管理；工具执行时复查开关，覆盖运行期间切换的情况。
- 基线是 `desktop-app-v2` 当前工作树。第一阶段源码和测试存在未提交修改；实现切入前确认集成基线包含约定的 `MemorySection`、项目目录、Agent 记忆开关和认证传输。有其他改动时保留相关调用方并重新核对接线，第一阶段的数据升级切换单独验证。[第一阶段集体测试记录](../verifications/2026-12-02-runtime-memory-collective-test.md)

## 2. 工作区、存储与一致性

### 工作区和路径

从侧栏 `project_entries` 提取服务器确认的项目路径，复用工作区稳定身份解析。将现有 `gateway_services.py` 的目录构造提取为 Agent、Gateway 可共同调用的读取入口。只纳入仍可用目录且身份解析成功的项目，过滤全局键 `default`，按稳定 ID 去重。列表返回 `{id, name}`，同名时界面显示短 ID 以区分。所有 WebUI 读写逐次校验项目 ID 在当前目录中；不存在的文档和其他项目的文档统一返回 `DOCUMENT_NOT_FOUND`。项目从侧栏移除后隐藏，原目录重新登记且身份相同时恢复可见。项目路径变更但身份稳定时，文档归属保持一致。[当前项目目录](../../nanobot/webui/gateway_services.py#L155) · [工作区身份解析](../../nanobot/memory/provenance.py#L115)

主 Agent 在构造主用户回合 `RequestContext` 时按当前消息和会话元数据的优先级读取显式项目路径。项目文档使用严格解析，路径失效时直接拒绝，避免默认执行目录被误用为文档归属。通过登记校验后把稳定 ID 固定在同一个回合状态中。文档服务每次调用时核对该 ID 仍有效，项目移除后拒绝后续操作。模型入参不开放 `workspaceId` 或文件路径。Gateway 和 Agent 都从宿主配置的工作区根路径确定资料目录。[回合上下文](../../nanobot/agent/loop.py) · [项目文档作用域](../../nanobot/memory/project_document_scopes.py)

### 表与 Markdown 文件

存储根目录为 `<宿主工作区>/memory/project-documents/`，目录库为 `index.db`，正文为 `bodies/<服务端生成的 UUID>.md`。文件名由服务生成，与输入标题、文档 ID 和项目路径无关。将 CRLF、CR 统一为 LF 后编码 UTF-8，保留缩进、行内空格和末尾换行。纯空白、NUL、孤立 UTF-16 代理项返回 `INVALID_INPUT`。`contentHash = SHA-256(最终 Markdown 字节)`，`sizeBytes` 取同一组字节长度。文件由应用管理，用户通过编辑器修改。

| 表 | 字段和约束 |
| --- | --- |
| `project_documents` | `id` UUID 主键、`workspace_id`、`title`、`description`、`body_key` UUID、`content_hash`、`size_bytes`、`revision` 从 1 起、`status` 枚举 `active/archived`、`created_at`、`updated_at`、`archived_at` 可空。按 `(workspace_id, status, updated_at, id)` 索引，同项目内 `(workspace_id, content_hash)` 唯一。 |
| `project_document_scopes` | `workspace_id` 主键、`list_revision` 从 0 起。每次成功变更递增一次；无变化和幂等回放维持原值。 |
| `project_document_requests` | `(workspace_id, request_id)` 主键，存规范化写请求摘要和成功回执，不存 Markdown。保留 24 小时供同一请求安全重试，按过期时间清理。回执反映原提交，当前状态以重新读取为准。 |

目录库使用幂等版本初始化。单篇上限 `256 KiB`，每项目最多 500 篇活跃文档，活跃正文合计上限 `10 MiB`。等于上限可保存。Agent 活跃搜索最多读取 500 个文件和 `10 MiB` 正文。新建和更新用同一事务计算对容量的净影响。完全相同的正文在同项目返回 `DOCUMENT_DUPLICATE`，附已存在文档 ID 与状态。同一文档保存相同数据返回 `unchanged`。版本失配返回 `REVISION_CONFLICT`。不同项目允许相同正文。[原规格容量和写入规则](../specs/2026-12-02-runtime-memory-spec.md#后续阶段沿用的写入规则)

### 提交、读一致性和恢复

1. 每次写使用目录库独立连接的 `BEGIN IMMEDIATE`。在事务里按项目查找 ID，验证 `expectedRevision`、状态、重复与容量。已存在的 `requestId` 先比对操作和规范化请求摘要，完全相同回放原回执，内容不同返回 `REQUEST_ID_CONFLICT`。版本比较在 `unchanged` 判断之前。
2. 正文变化时，在 `bodies/` 下排他创建随机临时文件，写入、刷盘，再原子改名到全新的正文键。平台支持目录刷盘时同步目录，实际 IO 失败回滚。数据库连接使用 `synchronous=FULL`。正文成功落盘后才更新引用、摘要、版本、范围版本和幂等回执，提交后返回成功。仅改标题、简介或归档时复用正文引用。归档只更新状态、时间及版本，同事务释放活跃配额。
3. 详情与 Agent 搜索使用显式 SQLite 读事务，将当前引用与对应文件读取、长度和哈希校验放进同一快照。目录库固定使用 SQLite 回滚日志模式（`DELETE`）。清扫必须取得 `BEGIN EXCLUSIVE`，等待已有读快照结束，再删除严格匹配应用命名的无引用正文及残留临时文件。清扫在启动后和成功写入后有界重试，锁忙时下次重试，清扫失败单独记录。禁止根据单次提交异常直接删除新正文，先用新连接核对引用，覆盖提交结果不明确的情况。
4. 版本指向的文件不可读、字节数或哈希失配，返回 `DOCUMENT_INTEGRITY_ERROR`。搜索碰到损坏条目时返回可见错误，避免把不完整查询当作无匹配并允许新建。日志仅记文档 ID、错误类别与操作。备份或迁移时停写并复制整个 `project-documents/` 目录。

## 3. 接口契约

公共字段用 `camelCase`。`DocumentSummary = {id, workspaceId, title, description, status, revision, contentHash, sizeBytes, createdAt, updatedAt, archivedAt}`。时间为 UTC ISO 8601，`archivedAt` 未归档时为 `null`。`DocumentDetail = DocumentSummary & {content}`。`usage = {activeBytes, activeLimitBytes, activeCount, activeCountLimit, maxDocumentBytes}`，使用同一事务快照计算。

### WebUI

下面路径均相对于 `/api/settings/memory/project-documents`。HTTP 读取用现有 Bearer 认证；写入通过 WebSocket action 映射到 settings 内部路由。

| 通道 | 路径或 action | 入参 → 成功返回 |
| --- | --- | --- |
| HTTP GET | `/workspaces` | 无 → `{items: [{id, name}]}` |
| HTTP GET | `/`（实际 URL 无末尾 `/`） | `workspaceId`、`status=active\|archived` 默认 active、可选 `query`、`cursor` → `{items: DocumentSummary[], nextCursor: string\|null, usage}` |
| HTTP GET | `/detail` | `workspaceId,id` → `{document: DocumentDetail}` |
| WS | `memory.project_document_create` → `/create` | `{workspaceId, requestId, title, description?, content}` → 写入回执 |
| WS | `memory.project_document_update` → `/update` | `{workspaceId,id,requestId,expectedRevision,title?,description?,content?}` → 写入回执 |
| WS | `memory.project_document_archive` → `/archive` | `{workspaceId,id,requestId,expectedRevision}` → 写入回执 |

回执为 `{outcome: 'created' | 'updated' | 'archived' | 'unchanged', document: DocumentSummary, usage}`。`requestId` 为前端每次提交生成的 UUID，从超时到明确完成前固定其载荷与 ID。WS 写回执不回传正文，成功后重取详情和列表。标题去首尾空白、必填、最多 120 Unicode 码点，简介最多 500 码点且空字符串表示清空。`null` 和未知字段拒绝。更新至少提供一个可编辑字段；省略字段保持当前值。

管理列表按经 NFKC 和 casefold 处理的标题、简介搜索，保持和 Agent 正文检索的用途区分。排序固定为 `(updatedAt DESC, id DESC)`，一页 30 条。游标包含项目、状态、规范化查询、`listRevision` 和最后一个排序键；解码后校验字段和大小，查询仍强制作用域。筛选不一致返回 `INVALID_INPUT`，版本过期返回 `CURSOR_STALE`，前端从首屏重载。查询不含 Markdown 正文，详情才读取全文。

| 错误 | HTTP 读取状态 | WebUI 行为 |
| --- | --- | --- |
| `INVALID_INPUT`、`DOCUMENT_TOO_LARGE` | 400、413 | 提示具体字段或正文上限，保留输入 |
| `PROJECT_REQUIRED`、`DOCUMENT_NOT_FOUND` | 404 | 重新读取项目目录或列表；未保存稿可复制 |
| `REVISION_CONFLICT`、`DOCUMENT_ARCHIVED` | 409 | 保留本地稿并载入当前版。活跃时由用户确认如何继续，已归档时可复制稿件 |
| `DOCUMENT_DUPLICATE`、`ACTIVE_CAPACITY_EXCEEDED`、`REQUEST_ID_CONFLICT`、`CURSOR_STALE` | 409 | 打开同项目已有文档、提示容量、重新核对写入结果或重载第一页 |
| `STORE_BUSY`、`STORAGE_UNAVAILABLE`、`DOCUMENT_INTEGRITY_ERROR` | 503 | 显示失败与重试入口，完整性错误显示文档 ID |

HTTP 业务错误结构为 `{error, code, details?}`，在客户端解析业务字段，保留既有 `request()` 调用方的状态及消息行为。WS 当前通用 `mutation()` 会重包异常，项目文档的业务结果走可判别回执 `{ok:true,result}` 或 `{ok:false,error:{code,message,details?}}`。认证、断连、响应超时仍用传输层错误。前端仅在 `ok:true` 时当作提交成功。认证失败沿用 Gateway 的认证刷新或重新连接流程。继续用 `requestMutation()` 校验完整 WebSocket 帧长度，捕获其 413 并保留编辑稿。它会检查含 JSON 转义和信封的实际字节数，适配用户配置的较小帧限制。[WebUI 请求封装](../../webui/src/lib/api.ts#L60) · [WebSocket 客户端](../../webui/src/lib/zhixu-client.ts#L962) · [WebSocket 写路由](../../nanobot/webui/ws_http.py#L519)

### Agent 工具

| 工具 | 入参 | 成功回执 |
| --- | --- | --- |
| `document_search` | `{query, limit?=4, includeArchived?=false, id?}`；`query` 去空白后 1–200 码点，`limit` 为 1–4 的整数。`id` 可限定单篇；`includeArchived=true` 必须带已知 `id`。 | `{items: [{id,title,revision,status,snippet,startLine,endLine}]}`；零命中返回 `items: []`。 |
| `document_create` | `{title,description?,content}`；当轮须先成功完成查询，允许查询结果为空。 | 写入回执；无全文。 |
| `document_manage` | `action=create` 与 `document_create` 字段一致；`action=update` 接 `id,expectedRevision` 和补丁字段；`action=archive` 只接 `id,expectedRevision`。 | 写入回执；无全文。 |

同一文档由 WebUI 按 `id` 打开，工具查询按 `id` 和 `revision` 回传证据。以下为工具响应样例，片段来自原文第 8 行。

```json
{"items":[{"id":"a876076a-4a7e-4058-b645-f364d01122ac","title":"网关部署","revision":2,"status":"active","snippet":"本地联调先启动网关，再打开 WebUI。","startLine":8,"endLine":8}]}
```

工具 schema 与执行层都按动作校验字段。三者调用同一文档服务，Agent 业务错误用 `ToolResult.error` 给出稳定 `code`。关态为 `MEMORY_DISABLED`，无有效项目或受支持回合为 `PROJECT_REQUIRED`，重复查询为 `SEARCH_LIMIT_REACHED`，未完成写前搜索为 `SEARCH_REQUIRED`。搜索状态保存在主用户回合对象中，由 `RequestContext.attributes` 传给工具。校验入参、项目和开关后，在首次 `await` 前占用查询资格。并行调用时只有先占用的一次进入后端。存储失败仍占用该轮资格，回执提示下轮重试。查询成功且范围为项目活跃集合（`id` 省略，`includeArchived=false`）才放行当轮创建。无效参数不消耗资格。下一主用户回合新建状态。工具按主回合当前开关过滤，并在执行开始时二次复查，支持进程内从关闭切到开启。SQLite 和文件操作在线程中执行，设置连接锁超时并映射 `STORE_BUSY`。[工具上下文](../../nanobot/agent/tools/context.py) · [既有工具装配](../../nanobot/agent/loop.py#L1284)

正文检索按工作区和状态先过滤，再在 Markdown 正文上做文字匹配。规范化为 NFKC、casefold；以空白切分查询为至多 8 个非空词，要求同一原始行包含所有词，以支持无空格中文和混合大小写。超过 8 个词返回 `INVALID_INPUT`。以命中词总次数降序，再按 `(updatedAt, id)` 倒序打破平局。每篇只返回最高分的一处命中，平分取最早行；突出位置由规范化字符回映到原文索引。片段以命中为中心截取最多 240 个原文明文码点，行号从 1 起，省略处加 `…` 并计入上限。多词跨越窗口时优先围绕第一个匹配的位置。已知 ID 跨工作区查询返回 `DOCUMENT_NOT_FOUND`。模型指引要求把片段当作项目资料引用，留意归档状态，并根据检索结果避免语义重复。

## 4. 管理页交互

记忆中心新增「项目文档」页签。顶部提供项目选择、活跃／归档切换、按标题和简介搜索、容量及「新建文档」。中部列表显示标题、简介、更新时间、状态，点击打开详情。宽屏列表与详情并排，窄屏详情独占视图并有「返回列表」，编辑区域切换「编辑／预览」。使用现有 Dialog、AlertDialog、SegmentedControl 和通知样式，新增文案同时进入中英文词条。

| 用户动作或状态 | 页面反馈与请求 |
| --- | --- |
| 首次进入 | 先请求项目目录，要求选择工作区再请求文档。没有项目时给出侧栏添加指引。读取失败提供「重试」。 |
| 选择项目、切换状态、输入搜索 | 切换后清掉旧项目的列表与选中文档，搜索防抖 250 ms；请求按 `workspaceId + status + query + generation` 隔离。可取消的读取用 `AbortController`，所有回调检查 generation，迟到结果无权更新当前页。空项目、空搜索、归档为空分别展示对应状态。分页「加载更多」按 ID 合并。 |
| 新建 | 录入标题、简介和 Markdown。预览与编辑共用同一稿件；输入校验与服务端规则一致，正文按统一换行后的 `TextEncoder` 字节数显示，服务端回执提供活跃篇数和容量。保存时禁用重复提交。成功后停在活跃列表并打开该文档，筛选会隐藏新文档时清除查询。 |
| 编辑 | 从详情复制出本地稿及 `revision`。保存失败保留稿件。`REVISION_CONFLICT` 展示当前服务端版本与本地稿，提供「复制我的稿件」「载入服务器版本」以及用户确认后的重新编辑入口。重试前取得最新版本并生成新的请求 ID。正文只在用户明确选择后才被替换。 |
| 退出有改动的编辑器 | 切项目、切页签、返回、关弹窗和 Esc 走同一确认，选择继续编辑或放弃。保存处理中维持当前编辑器；断连或超时后允许复制内容，并提供「核对并重试」以原 `requestId` 和原载荷重放。超过 24 小时先重新读取目标、核对当前状态。 |
| 归档 | 显示目标标题及确认文案，提交 `expectedRevision`。成功后从活跃列表移除，提供「查看归档」进入归档标签并打开该文档。再次归档回 `DOCUMENT_ARCHIVED` 或版本冲突；详情可阅读、复制 Markdown，无编辑按钮。 |
| 提交成功但刷新失败 | 标记「已保存，刷新失败」，保留回执提示和手动刷新入口，禁用以旧版本重复编辑。后续刷新不重发写请求。页面重新获得焦点时有界刷新列表和非编辑态详情，Agent 写入随刷新可见。 |

预览复用 Streamdown 的 Markdown 能力，走文档专用受限配置。正文的原生 HTML 不进入 DOM，图片和嵌入媒体渲染成文字，禁止访问本机或外部资源来生成预览。链接只显示文字。焦点进入编辑和确认窗口，关闭后回到触发控件；切换页签和状态支持键盘，错误用 `role=alert`，加载与已保存用 `aria-live`。在 360 px 宽度操作完整流程，宽代码块在内容区内部滚动。[现有记忆中心](../../webui/src/components/settings/memory/MemorySection.tsx) · [现有 Markdown 渲染栈](../../webui/src/components/MarkdownTextRenderer.tsx#L797)

## 5. 实施顺序

### 任务 1 · 持久化与作用域

文件为新增 `nanobot/memory/project_documents.py`、`nanobot/memory/project_document_store.py`、`nanobot/memory/project_document_scopes.py` 和 `tests/memory/test_project_document_store.py`。

- [ ] 先写 `test_same_project_round_trip`、`test_cross_project_id_is_not_found`、`test_concurrent_writers_respect_scope_quota`、`test_parallel_same_revision_only_one_commits`、`test_failed_commit_keeps_previous_body`、`test_cleanup_waits_for_read_snapshot`、`test_retry_replays_receipt_after_reopen`、`test_legacy_memory_database_is_untouched`。故障在文件落盘前、改名后和数据库提交回执前分别注入，重新打开检查 SQLite 引用、实际 `.md` 文件、哈希和容量。加入移除／恢复登记、空项目、UTF-8 上限及标题含路径分隔符的输入。
- [ ] `uv run --no-sync pytest tests/memory/test_project_document_store.py -q`，记录实现前缺少模块或契约的失败。
- [ ] 实现 `ProjectDocumentStore` 的连接、schema、事务与文件 IO；实现 `ProjectDocumentService.list/detail/create/update/archive/search`，共用项目校验。实现 `registered_project_scopes()` 并让现有 Gateway 目录装配复用该入口。按第 2 节实现 idempotency 与清扫，测试写入隔离到临时配置和临时目录。
- [ ] 复跑同一命令至全绿，审阅事务与释放锁顺序，若按任务提交，使用 Lore 提交协议记录实际结果。

### 任务 2 · Agent 工具与回合限制

文件为新增 `nanobot/agent/tools/project_documents.py` 和 `tests/agent/tools/test_project_documents.py`，修改 `nanobot/agent/loop.py`。工具模块导出三个 Tool 类，由 `ToolLoader` 发现。

- [ ] 先写 `test_parallel_searches_use_one_turn_slot`、`test_next_turn_has_new_slot`、`test_create_requires_full_active_scope_search`、`test_tool_search_snippets_are_bounded`、`test_archived_lookup_requires_known_id`、`test_missing_project_and_disabled_memory_deny_tools`。经 `await ToolRegistry.execute` 与正常主回合构造验证工具确实可用；覆盖无效搜索之后改参、存储失败后同轮再搜、子代理无回合权限、中文和大小写匹配。
- [ ] `uv run --no-sync pytest tests/agent/tools/test_project_documents.py -q`，记录实现前失败。
- [ ] 接入主用户 `RequestContext` 和懒加载文档服务；通过 schema、执行器和回合状态落地第 3 节。查询测试检查工具结果字段、正文总长度和行号，避免无意传出全文。
- [ ] 复跑同一命令与 `uv run --no-sync pytest tests/memory/test_runtime_memory_tool.py -q`，全绿后按 Lore 协议记录结果。

### 任务 3 · Gateway 读取与写入

文件为新增 `nanobot/webui/project_documents_api.py`、`tests/webui/test_project_documents_routes.py`，修改 `nanobot/webui/memory_routes.py`、`settings_routes.py`、`gateway_services.py`、`ws_http.py`。

- [ ] 先写 `test_authenticated_http_and_ws_round_trip`、`test_http_mutation_and_unauthenticated_socket_are_rejected`、`test_no_cross_project_detail_or_mutation`、`test_ws_domain_error_has_code`、`test_stale_cursor_is_rejected`、`test_agent_and_gateway_share_one_document`。集成测试通过真实 Gateway 装配，在同一临时数据根和两个登记项目上消费认证 HTTP 及 WS 线上帧；断言 HTTP 状态、WS 应用回执、工具收到的版本和磁盘正文。
- [ ] `uv run --no-sync pytest tests/webui/test_project_documents_routes.py -q`，记录实现前路由缺失或预期契约失败。
- [ ] 接入 settings 动作、`_SYSTEM_ROUTES`、mutation 白名单及 `_WEBUI_MUTATION_PATHS`；通过真实 Gateway 装配同一文档根和项目目录。后端校验查询、payload 类型、访问权限和版本。写入在现有后台分派机制可用时复用，避免文件 IO 阻塞 WebSocket 循环；用接口测试校验结果序列化与错误映射。
- [ ] 复跑同一命令和 `uv run --no-sync pytest tests/webui/test_memory_routes.py tests/webui/test_memory_ws.py -q`，全绿后按 Lore 协议记录结果。

### 任务 4 · 记忆中心和浏览器联调

文件为新增 `webui/src/components/settings/memory/ProjectDocumentsView.tsx`、`ProjectDocumentEditor.tsx`、`webui/src/tests/api-project-documents.test.ts`、`webui/src/tests/project-documents-view.test.tsx`，修改 `webui/src/lib/api.ts`、`MemorySection.tsx`、`webui/src/i18n/locales/{zh-CN,en}/common.json`。

- [ ] 先写交互测试 `createsPreviewsAndReopensMarkdown`、`ignoresPreviousWorkspaceResponse`、`preservesDraftOnConflict`、`reusesRequestIdAfterTimeout`、`showsRefreshErrorAfterCommittedSave`、`archivesAndOpensReadOnlyDetail`、`promptsBeforeDiscardingDraft`。客户端测试断言方法、URL 转义、认证、WS action、错误解码及帧上限。预览测试断言恶意或外链文档没有主动加载资源。
- [ ] `cd webui && bun run test src/tests/api-project-documents.test.ts src/tests/project-documents-view.test.tsx`，记录实现前失败。
- [ ] 接入第 3 节的 API 和第 4 节的页面状态。组件测试用实际事件驱动按钮、表单、选择器，延迟响应验证请求乱序。调整 `MemorySection` 的页签切换以处理有改动的编辑器。
- [ ] 复跑同一命令，随后跑 `cd webui && bun run lint` 与 `cd webui && bun run build`。带真实 Gateway 用浏览器执行第 6 节流程，记录 HTTP／WS 回执及 360 px / 桌面布局截图。用固定响应的测试 provider 驱动真实工具调用，避免依赖模型自由选择工具。按 Lore 协议记录实际结果。

## 6. 实施验收

| 检查 | 可判定通过条件 |
| --- | --- |
| 管理页 → Agent | 项目 A 用管理页创建一篇含中文、列表与代码块的 Markdown。重开页面仍能打开原文；项目 A 的 Agent 新回合只收到命中片段、正确行号与 `active`，项目 B 同关键词结果为空。 |
| Agent → 管理页 | 在项目 A 首次查询后，用工具新增另一篇文档，管理页刷新后可读。Agent 在新回合查询到该文档的版本后更新，管理页载入新版本。两侧写入回执和 Markdown 哈希、版本一致。 |
| 并发与失败 | 两个浏览器用同一版本编辑，一次提交成功，一次冲突且输入保留。模拟服务提交后丢失 WS 响应，原请求 ID 重试只有一份文档及一次版本变化。磁盘异常时，页面和工具均得到失败回执，重启后已有版本可读。 |
| 归档与预算 | 手动归档后活跃列表和普通 Agent 搜索不再出现，归档列表可打开全文，Agent 带已知 ID 查询得到 `archived` 片段，活跃容量下降。并行两次搜索只执行一次，切到下一回合可恢复。 |
| 隔离和前端状态 | 未登记工作区、他项目 ID、无项目回合及未认证调用得到约定错误。快速切项目时迟到响应不覆盖当前页面。窄屏和键盘能完成新建、预览、编辑及归档。 |
| 兼容回归 | 记忆开关对 Agent 和管理页按第 1 节生效。旧运行时记忆、语义记忆和会话历史用现有集成测试复验；重启 Gateway 后现有库和项目文档均可读取。 |

实施期间记录实际命令和退出状态。最后运行 `uv run --no-sync pytest tests/memory tests/agent/tools tests/webui -q`、`uv run --no-sync ruff check nanobot/ tests/`、`uv run --no-sync basedpyright`、`cd webui && bun run test`、`cd webui && bun run lint`、`cd webui && bun run build`。如有基线失败，在相同环境复跑干净基线并记录用例、失败原因和与本次改动的关系。发布判断以真实 Gateway 联调、并发／故障用例、回归证据为准。

## Next

- 确认文档后可使用「开始实现」。
- 如需调整存储、工具语义或界面交互，可直接指出对应章节。

## 实施补充

按用户实际操作要求，管理页增加永久删除。使用认证 WebSocket `memory.project_document_delete`，载荷为 `{workspaceId,id,requestId,expectedRevision}`，结果为 `{outcome:"deleted",id,usage}`。活跃和归档文档共用版本校验、作用域和幂等回执。Agent 工具继续提供新建、更新和归档。

按参考图更新项目档案管理页。容量使用服务端 `archivedCount` 与字节统计，详情显示安全的 `storageRef` 及来源路径。管理页新建和更新可传 `sourcePaths: string[]`，SQLite 目录库 v1 升级到 v2 后可继续读取已有 Markdown 和写入回执。来源路径作为相对路径文本保存。
