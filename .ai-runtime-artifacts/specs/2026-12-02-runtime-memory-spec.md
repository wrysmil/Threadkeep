---
artifact: spec
route: superpowers:brainstorming
skills:
  - brainstorming
  - source-driven-development
  - dsh-doc
skills_evidence:
  - ~/.agents/skills/brainstorming/SKILL.md
  - .claude/skills/source-driven-development/SKILL.md
source:
  - 用户本轮需求
  - harness-kit/core/routing.md
  - nanobot/memory/database.py
  - nanobot/agent/loop.py
  - nanobot/webui/memory_routes.py
  - webui/src/components/settings/memory/MemorySection.tsx
created_at: 2026-12-02
status: draft
approved: false
---

# 知序 Agent 记忆改造：第一阶段引入运行时记忆

第一阶段提供可独立验收的运行时记忆。用户可以在记忆中心维护画像和工作规则，Agent 可用工具修改条目，后续会话会加载适用的条目。方案以 `desktop-app-v2` 的实际代码为基线。[技术栈](../stack/2026-12-02-agent-memory-stack.md)

## 交付顺序

| 阶段 | 交付与验收 |
| --- | --- |
| 1. 运行时记忆 | 结构化存储、Agent 工具、管理页、后续回合注入。以管理页新增、Agent 修改、重开会话后生效的完整链路验收。 |
| 2. 项目文档 | 独立的 Markdown 文档和管理页，提供 `document_search`、`document_create`、`document_manage`。验证工作区隔离、一轮一次搜索、结果只带匹配片段和归档状态。 |
| 3. [语义记忆与记忆空间](2026-12-03-semantic-memory-implementation.md) | 在现有语义库与管理页上提供 `memory_recall`、`memory_related`、`memory_remember`、`memory_link`、`memory_forget` 对应能力。复用已有检索，新增真实关系，撤下旧会话草稿与情节记忆的活跃写入、检索、API 和页面。保留旧数据，供升级验证、回滚及必要时导出。 |
| 4. 写入与提取策略 | 接入当轮写入、空闲审查、跨层查重、容量维护、项目文档冷归档索引和手动长期保存。按用户给出的写入规则验收，核对每条实际写入回执。 |

## 现有行为与设计选择

旧工作记忆以会话为单位读写，内容用于保留当前会话焦点。新工作记忆以工作区为范围，记录用户明确提出的长期工作规则。当前 `USER.md` 和 `MEMORY.md` 还有旧生命周期写出的派生内容，首阶段避免路径冲突。旧会话草稿、情节记忆及语义库在首阶段继续运行。[会话草稿读取](../../nanobot/agent/loop.py#L792) · [现有记忆实现对比](../research/2026-11-18-mnemon-vs-zhixu-memory-and-self-evolution.md#2-逐维度对比)

1. **推荐：现有 SQLite 中新增运行时记忆表。** 复用应用已有存储路径、锁与升级入口。Agent 和管理页可以在同一事务内校验容量、消除重复并提交修改。
2. **独立 JSON。** 更接近 Mnemon 文件布局，也方便直接导出。应用需要额外维护跨进程加锁、原子写入和异常恢复，收益主要在文件兼容。
3. **直接编辑现有 Markdown。** 用户容易手工浏览，但会遇到旧生命周期覆盖，还要额外定义可靠的条目标识、并发修改和分支元数据存储方式。

## 存储和作用域

每条记录保存稳定 ID、`target`、内容、重要性、工作区、可选分支，以及创建和更新时间。使用当前数据库的增量建表方式，已有库可直接升级。用户画像归属当前知序配置的默认范围。项目会话读取画像、默认工作规则和本项目工作规则，写入 `target=memory` 时落到当前项目。无明确项目的会话读取并写入默认工作规则。项目归属由宿主解析，工具参数无权改变它。[数据库升级入口](../../nanobot/memory/database.py#L344) · [工作区解析](../../nanobot/agent/loop.py#L2850)

会话执行目录、记忆归属与数据库实际路径需要分别处理。工具请求总有可能带默认执行目录，只有知序确认的会话工作区才表示项目归属。显式选中的项目如果无法解析存储键，Agent 拒绝工作规则写入；无项目会话才写入默认工作规则。管理页使用已登记的工作区选项，禁止传入任意本机路径。项目会话里可读到默认工作规则，修改默认工作规则走管理页的默认范围，避免用 `old_text` 误改继承的条目。[工具执行目录](../../nanobot/agent/loop.py#L1332) · [工作区隔离键](../../nanobot/memory/provenance.py#L115) · [WebUI 记忆服务](../../nanobot/webui/gateway_services.py#L155)

工作规则可限定 Git 分支。普通 Git 分支下只加载未限定或匹配当前分支的条目。无 Git 或分离 HEAD 时加载该工作区的全部条目，沿用 Mnemon 的投影口径。初始字节上限为用户画像 `4 KiB`、每个范围的工作记忆 `10 KiB`。按 UTF-8 统计规范化正文和条目分隔符；超限保留当前数据并返回明确错误。容量压缩和归档在第四阶段接入。[Mnemon 容量默认值](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-source-runtime/src/defaults.ts:1>) · [分支投影规则](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-strategy-default-three-tier/src/guidance.ts:21>)

## Agent 工具与管理入口

工具建议命名为 `runtime_memory`，通过现有 `ToolLoader` 暴露。入参沿用用户给出的字段。`add` 需要 `content`，`replace` 需要 `old_text` 和 `content`，`remove` 需要 `old_text`。`old_text` 先匹配完整内容，其次匹配唯一片段；零匹配或多匹配时返回错误。新增时 `importance` 缺省为 `normal`；替换时省略 `importance` 保留原值。`target=user` 仅接受省略 `branches` 或 `[]`，`target=memory` 替换时省略分支保留原范围，传 `[]` 取消范围限制。[工具注册入口](../../nanobot/agent/loop.py#L1201) · [Mnemon 匹配与替换](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-source-runtime/src/controller.ts:249>)

正文去除首尾空白并合并连续空白。以工作区和 `target` 为边界做规范化正文的精确去重；标点与实际字间空格保留。重复新增返回 `Entry already exists (no duplicate added).`，条目数和版本保持原值。替换产生重复时返回明确冲突。读取、判断、配额检查及写入在同一 SQLite 写事务完成，提交后才返回 `success`、`message`、`target`、`entryCount`、`usage`、`revision` 以及对应的 `added`、`replaced` 或 `removed`。超限、权限错误、模糊匹配均无部分写入。[Mnemon 正文规范化](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-source-runtime/src/controller.ts:165>)

管理页沿用记忆中心，新增运行时记忆入口。用户可切换「用户画像」和「工作记忆」，工作记忆提供工作区选择。页面显示条目内容、重要性、条目数和容量，提供新增、编辑、删除和工作记忆的分支设置。列表采用紧凑行距，复用知序现有分段控件、表单及反馈。管理入口按稳定 ID 操作，并使用编辑时读取的版本检测并发修改。页面和工具调用同一存储服务。当前对话未收到图 1 和图 2，布局先以知序组件和用户描述为依据，视觉对照待图片补充。[当前记忆中心](../../webui/src/components/settings/memory/MemorySection.tsx#L75)

## 加载与失败处理

主 Agent 每个新回合取一次运行时快照，按画像和工作规则展示。条目作为历史数据引用，当前用户指令优先。Agent 侧工具写入和自动加载遵守现有记忆开关，用户仍可通过已认证的管理页管理存量。读取失败只跳过新快照并记录错误，聊天照常进行。首阶段通过工具说明约束写入为用户明确提供的长期偏好或规则，后台空闲提取在第四阶段切换。[现有写入开关](../../nanobot/agent/loop.py#L692) · [Mnemon 主 Agent 写入规则](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-strategy-default-three-tier/src/guidance.ts:13>)

## 后续阶段沿用的写入规则

- 按当轮用户意图与知识性质选择画像、工作记忆、项目文档或长期记忆。收到明确不写的指令时跳过自动写入。旧证据只有在用户明确要求保存那段证据时才可写回。
- 项目文档创建前检索覆盖情况。`contentHash` 用于完整性辨别，语义重复由搜索结果和写入判断处理。长期记忆写前先召回查重，继续复用知序已有的语义记忆去重，具体行为在第三阶段核对。
- 空闲审查基线为静默 30 秒、冷却 5 分钟、每会话最多 20 次。显式记忆意图可越过内容量门槛，仍需结合活动积分和宿主开关；新回合到来时取消待执行审查。宿主在第一次放行写操作时锁定工作规则或文档其中一层，画像独立。后台只允许新建文档，不提供长期记忆写工具。开启人工确认时停止自动审查。[Mnemon 默认值](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/src/host/protocol/config.ts:92>) · [审查写入隔离](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/src/host/review-tools.ts:35>)
- Mnemon 的轮内自动捕获取决于启用的策略贡献和当前可用写入口。知序的长期记忆入口采用用户指定的规则，面向明确的持久保存意图以及后续容量维护。项目文档超过活跃容量时的归档与冷索引在第四阶段以回执为准；手动归档走对应文档工具。[自动捕获装配条件](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-strategy-default-three-tier/src/strategy.ts:58>) · [Mnemon 审查时序](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/docs/zh-CN/reference/workflows.md:320>)

## 参考行为核对

| 参考行为 | 源码结果与知序的验收口径 |
| --- | --- |
| 运行时去重 | 首尾空白去除，连续空白折叠为一个空格。`用户是程序员` 和 `用户是 程序员` 是两条；后者与用制表符或换行替代该空格的写法是同一条。测试同时覆盖这两类输入和标点差异。[Mnemon 规范化](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-source-runtime/src/controller.ts:165>) |
| 空闲审查启动 | 积分和待整理内容是两道独立条件。累计活动至少 5 分。内容条件取累计用户文本 320 字符、累计助手文本 600 字符、已完成的非记忆工具调用或显式记忆意图之一。显式意图满足内容条件，积分仍单独检查。当前轮禁写时跳过审查。[评分](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/src/host/review-activity.ts:1>) · [调度检查](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/src/host/lifecycle.ts:620>) · [内容准入](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/src/host/lifecycle.ts:838>) |
| 轮内主动记录 | Mnemon 可选增强的默认指引允许记一条来自用户的长期偏好、纠正或已确定的项目事实。知序按用户给出的四种归属规则写入，目的地由候选类型和用户意图决定。[主动记录默认指引](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-strategy-auto-capture/src/index.ts:16>) |
| 项目文档容量 | `document_create` 超限时返回错误。主 Agent 的 `document_manage` 创建或更新走容量预检，先归档最久未访问的合格文档；更新时排除正在更新的文档。显式 `archive` 可直接触发归档。第四阶段验收时分别测试这三条路径。[工具入口](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/src/host/tools.ts:303>) · [容量排序](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/plugins/dsh-mnemon-source-documents/src/controller.ts:237>) · [主 Agent 容量维护](</Users/mima0000/Documents/学习-001/源码学习/dsh-mnemon/src/host/document-archive.ts:65>) |

## 第一阶段验收

- 从已有数据库升级，历史语义和情节条目仍可读取。并发重复新增只产生一条，失败的写入保留现有条目。
- 覆盖精确去重、模糊匹配冲突、UTF-8 容量、画像与工作区隔离、分支更新和版本冲突。
- 从现有 Agent 工具入口完成新增和替换，后续正常会话加载对应条目。关闭记忆功能后 Agent 跳过自动加载与工具写入。
- 通过管理页验证新增、编辑、删除、错误恢复和窄屏布局。模型端与页面读到相同内容和使用量。
- 执行相关 Python 与 WebUI 测试、类型检查和前端构建，记录实际结果。

## Next

请评审第一阶段的存储、工作区边界和界面入口。方案获批后编写并执行首阶段计划。第二至第四阶段各自验收后推进。
