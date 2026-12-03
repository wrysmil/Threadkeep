---
artifact: spec
route: superpowers:brainstorming
created_at: 2026-12-03
status: complete
approved: true
skills_evidence:
  - .claude/skills/source-driven-development/SKILL.md
  - harness-kit/.agents/skills/api-and-interface-design/SKILL.md
---

# 第三阶段 · 语义记忆与记忆空间

以 [运行时记忆总方案](2026-12-02-runtime-memory-spec.md) 的第三阶段为范围。执行授权来自本次定时任务「完善下那个语一任务的文档，然后直接开始完成任务。并写前端」。方案二的项目文档功能已经在 `dd955c30` 交付。

## 调研结论

实施前的两份调研保留了当时的代码对照与候选方案。本次交付的行为以本页和接口契约为准。[Engram 衰减分析](../research/2026-12-03-engram-decay-analysis.md) · [语义记忆集成分析](../research/2026-12-03-semantic-memory-integration.md)

- Gentleman Engram 使用 SQLite FTS5 与 BM25。Raya Engram 同时使用关键词、向量与实体图，并额外调整留存与排序。知序复用已有 FTS5、中文词窗口降级及 Chroma 向量的 RRF，继续以相关性排序。重要性和访问次数用于展示、维护与评测，衰减继续服务归档。衰减曲线和复核策略属于独立评测，保留当前线上基线。[Gentleman Engram](https://github.com/Gentleman-Programming/engram) · [Raya Engram](https://github.com/raya-ac/engram)
- DSH 的运行时记忆、项目档案、记忆空间分别承担常驻指引、文档检索和长期证据。记忆空间采用「概览、检索、内容、实体」四个页签，支持按需召回、证据原文和真实关系。知序沿用本地库及现有工作区，不增加 Provider 配置。页面参考开源 dsh-mnemon `88576d4a` 的截图，适配知序导航、主题和窄屏。[DSH 记忆系统](https://github.com/omdsh-dev/dsh-mnemon)

## 行为和边界

- 工具提供 `memory_recall`、`memory_remember`、`memory_related`、`memory_link`、`memory_forget`。原三种工具兼容现有档案与调用协议。`memory_stats` 和 `consolidate_memory` 继续使用原入口。
- `smart` 为混合召回，`keyword` 为文本索引召回并复用中文回退，`basic` 为字面查找。默认返回最多 10 条当前有效的记忆，含真实 ID，分类过滤先于最终限额。WebUI 检索直接返回原文和分值；页面通过已有手动新增与编辑入口修改同一语义库。
- 记忆关系以真实 ID、关系类型和权重存储。每条边保持写入方向，`memory_related` 可以查询入边与出边。源端必须属于当前可写工作区，目标可在当前工作区或全局范围。同一关系重复提交只保留一条边。实体来自 `metadata.entities` 和结构化 `subject`，展开显示实际记忆。
- Agent 的遗忘按单条 ID 预览，确认绑定当前可写工作区、记录与版本；确认后沿用已有删除、副作用与证据抑制流程。管理页保留用户确认与现有认证写入入口。记忆总开关继续常开。
- 旧草稿和情节走兼容下线。新对话和抽取停止读写，页面与公开管理 API 撤下。旧 SQLite 表、来源关系与会话消息保留，支持升级、回滚、离线历史检查；没有破坏性物理迁移。评测需根据新活跃能力标注情节状态，并区分历史回放。
- 暂无确定的工作区不扩大可见集合。后台检索或向量不可用时文字检索仍可用。没有结果、加载失败与待重试在界面分别呈现。

## 验收

验证旧库升级、双向查询有向边、隔离与幂等、过期和被替换条目、中文召回、分类过滤、五工具正常注册、旧别名可用、精准确认删除、页面读写闭环及 390px 显示。核对旧情节和草稿记录仍在且新回合不使用，随后执行定向测试、静态检查和 WebUI 构建。

## Next

按 [实施计划](../plans/2026-12-03-semantic-memory-plan.md) 和 [接口契约](../contracts/2026-12-03-contract-semantic-memory.md) 实施并验证。
