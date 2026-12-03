---
artifact: implementation
route: orchestration:dispatcher-workflow
skills:
  - verification-before-completion
skills_evidence:
  - ~/.agents/skills/verification-before-completion/SKILL.md
source:
  - .ai-runtime-artifacts/specs/2026-12-02-runtime-memory-spec.md
  - .ai-runtime-artifacts/plans/2026-12-03-project-documents-plan.md
  - nanobot/memory/project_document_store.py
  - nanobot/memory/project_documents.py
  - nanobot/agent/tools/project_documents.py
  - nanobot/webui/project_documents_api.py
  - webui/src/components/settings/memory/ProjectDocumentsView.tsx
created_at: 2026-12-03
status: implemented
---

# 方案二：项目文档实现说明

## 交付结果

“记忆中心 → 项目文档”已经形成前后端闭环。用户可以在当前工作区新建、搜索、读取、编辑、归档和永久删除 Markdown 文档。Agent 与 WebUI 操作同一份存储，工作区、版本和幂等语义在两侧一致。

```text
WebUI 管理页
  ├─ HTTP GET ───────────────┐
  └─ 认证 WebSocket 写入 ────┤
                            ▼
                   ProjectDocumentService
                            │
              ┌─────────────┴─────────────┐
              ▼                           ▼
    SQLite 元数据目录             独立 Markdown 正文
              ▲
              │
Agent document_search
Agent document_create
Agent document_manage
```

## 存储模型

正文保存在 `<工作区>/memory/project-documents/bodies/<uuid>.md`，SQLite 文件为同目录下的 `index.db`。服务端生成正文文件名，标题和文档 ID 不进入文件路径。

`project_documents` 保存文档 ID、工作区 ID、标题、简介、正文引用、内容哈希、字节数、修订号、状态、时间戳和来源路径。`project_document_scopes` 保存每个工作区的列表修订号。`project_document_requests` 保存 24 小时内的幂等写回执。

目录库当前 `user_version=2`。v1 数据库启动时自动补充 `source_paths` 字段，再切换到 v2。旧运行时记忆库与项目文档目录库分开，互不改写。

## 一致性与容量

- 单篇 Markdown 上限为 256 KiB。
- 每个项目最多 500 篇活跃文档，活跃正文合计上限为 10 MiB。
- 写入使用 `BEGIN IMMEDIATE`，正文先写到同目录临时文件，刷盘后原子替换。
- 新建、更新、归档和删除都要求 `expectedRevision`，旧版本提交返回 `REVISION_CONFLICT`。
- 同一工作区内的重复正文返回 `DOCUMENT_DUPLICATE`。
- 相同 `requestId` 和相同载荷返回原回执。相同 ID 对应不同载荷返回 `REQUEST_ID_CONFLICT`。
- 详情和 Agent 搜索均校验文件字节数、SHA-256 和正文引用。
- 无引用正文由清扫流程处理。清扫失败只延迟维护，不会把已提交的业务写入改成失败。

## 工作区隔离

项目来自 WebUI 侧栏登记的 `project_entries`。项目路径必须存在、是绝对路径，并与持久化的 `.nanobot/workspace-id` 一致。`default` 不会成为项目文档作用域。

Gateway 的每次读写都会重新校验工作区 ID。跨项目文档 ID、已移除项目或未登记项目统一拒绝。Agent 工具入参不包含 `workspaceId` 或文件路径，当前项目由主用户回合上下文登记，工具只使用该回合固定的工作区 ID。

## WebUI 链路

| 类型 | 接口 | 用途 |
| --- | --- | --- |
| HTTP GET | `/api/settings/memory/project-documents/workspaces` | 读取当前可登记项目 |
| HTTP GET | `/api/settings/memory/project-documents` | 搜索和分页读取摘要 |
| HTTP GET | `/api/settings/memory/project-documents/detail` | 读取带正文的详情 |
| WebSocket | `memory.project_document_create` | 新建 |
| WebSocket | `memory.project_document_update` | 更新 |
| WebSocket | `memory.project_document_archive` | 归档 |
| WebSocket | `memory.project_document_delete` | 永久删除 |

HTTP 读取使用现有认证。写入使用认证 WebSocket，响应信封为 `{ok,result}` 或 `{ok,error}`，业务错误保留稳定 `code`、消息和可选 `details`。前端只把 `ok=true` 当成功。

前端使用可取消 GET、250 ms 搜索防抖和 generation 检查，切换项目后迟到响应不能覆盖当前页面。列表按 `(updatedAt DESC, id DESC)` 排序，一页 30 条，游标绑定工作区、状态、查询和列表修订号。

## Agent 工具

| 工具 | 行为 |
| --- | --- |
| `document_search` | 搜索当前项目，返回匹配文档的 ID、标题、修订号、状态、片段及行号。默认只查活跃文档。查询归档文档必须同时提供已知 ID 和 `includeArchived=true`。 |
| `document_create` | 创建当前项目的 Markdown。执行前必须在本主用户回合完成一次当前项目的活跃文档搜索。 |
| `document_manage` | `action=create` 创建，`action=update` 按修订号更新，`action=archive` 按修订号归档。 |

主用户回合的状态对象记录查询是否完成、是否覆盖完整活跃集合以及查询资格是否已占用。并行搜索由同一回合状态串行裁决，每个主用户回合最多完成一次有效搜索。无效参数不消耗资格，成功和存储失败都结束本回合的查询机会。

搜索先把查询和行文本分别做 NFKC、`casefold` 规范化，再按词匹配同一原始行。结果按命中次数、更新时间、ID 排序。每篇最多返回一处命中，片段最多 240 个原文字符，不会把整篇正文返回给模型。

## 管理页

页面位于“记忆中心 → 项目文档”，包含：

- 工作区选择、刷新和新建入口。
- 活跃、归档和容量三项概览。
- 标题/简介搜索、活跃/归档切换和分页。
- 左侧文档目录，右侧正文详情。
- 标题、简介、来源路径和 Markdown 正文编辑。
- 编辑/预览切换，预览不执行原生 HTML，不主动加载图片或远程资源。
- 活跃文档编辑、归档和删除，归档文档只读并可删除。
- 归档与删除确认框，取消不会发送写请求。
- 冲突时保留本地稿，支持复制、载入服务端版本或基于最新版本继续编辑。
- 超时或断连时保留原载荷与 `requestId`，支持同请求核对重试。
- 保存成功但刷新失败时明确提示，避免用旧版本重复编辑。
- 桌面双栏和窄屏单栏布局，360 px 下无页面级横向溢出。

### 动效

动效参考 [DesignBookmark Motion](https://designbookmark.com/motion)，采用短距离位移、透明度、描边和轻微阴影组合。页面区块和文档目录使用错峰入场，目录项悬停右移 2px，详情切换与编辑/预览切换使用 200ms 淡入上滑，容量进度以 500ms 过渡更新。

所有交互动效支持 `prefers-reduced-motion: reduce`。减少动态效果时取消入场、详情动画和过渡，保留颜色、描边与状态反馈，不依赖运动传达信息。

## 错误与安全边界

| 错误 | 状态 | 处理 |
| --- | --- | --- |
| `PROJECT_REQUIRED`、`DOCUMENT_NOT_FOUND` | 404 | 重新读取项目或文档；未保存稿仍可复制 |
| `INVALID_INPUT` | 400 | 指出具体字段并保留输入 |
| `DOCUMENT_TOO_LARGE` | 413 | 提示 256 KiB 单篇上限 |
| `REVISION_CONFLICT`、`DOCUMENT_ARCHIVED`、`DOCUMENT_DUPLICATE`、`ACTIVE_CAPACITY_EXCEEDED` | 409 | 重新读取版本、打开已有文档或提示容量 |
| `STORE_BUSY`、`STORAGE_UNAVAILABLE`、`DOCUMENT_INTEGRITY_ERROR` | 503 | 显示重试入口；完整性错误带文档 ID |

来源路径只接受工作区相对路径，最多 20 项。拒绝绝对路径、盘符路径、控制字符、孤立代理项和包含 `..` 的路径段。页面与工具都不会按来源路径读取任意宿主文件。

## 验证记录

| 验证 | 实际结果 |
| --- | --- |
| 后端、Agent、Gateway、记忆路由定向 pytest | `64 passed` |
| 项目文档与 Markdown 渲染 Vitest | `54 passed` |
| Python Ruff | `All checks passed!` |
| basedpyright | `0 errors, 0 warnings, 0 notes` |
| WebUI ESLint | 退出码 0 |
| TypeScript 与 Vite 生产构建 | 通过 |
| 真实 Chrome + 隔离 Gateway | 20 次项目文档 HTTP 读取成功；WebSocket 依次完成 `created`、`updated`、`archived`、`deleted`；浏览器运行时异常 0 |
| 真实动效计算样式 | 入场 `motion-fade-in-up` 220ms；目录悬停位移 2px；详情 200ms；减少动态效果时动画与过渡关闭且位移为 0px |
| 响应式 | 360 px 视口 `scrollWidth=360` |

浏览器截图与详细记录位于 [浏览器联调记录](../verifications/assets/2026-12-03-project-documents/browser-smoke.md)，集体验证结果见 [项目文档集体验证](../verifications/2026-12-03-project-documents-collective-test.md)。

## 主要实现文件

- [project_document_store.py](../../nanobot/memory/project_document_store.py)
- [project_documents.py](../../nanobot/memory/project_documents.py)
- [project_document_scopes.py](../../nanobot/memory/project_document_scopes.py)
- [project_documents.py](../../nanobot/agent/tools/project_documents.py)
- [project_documents_api.py](../../nanobot/webui/project_documents_api.py)
- [ProjectDocumentsView.tsx](../../webui/src/components/settings/memory/ProjectDocumentsView.tsx)
- [ProjectDocumentEditor.tsx](../../webui/src/components/settings/memory/ProjectDocumentEditor.tsx)

## 当前边界

- 本阶段提供手动归档和永久删除，不自动淘汰旧文档。
- 网页管理页支持删除，Agent 工具不提供永久删除。
- 搜索只返回匹配行附近片段，不自动把整篇文档注入每轮系统提示词。
- 未进行 Windows 和 Linux 桌面打包实机验证。
