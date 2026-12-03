---
artifact: review
route: frontend-visual-revision
source:
  - 用户提供的两张项目档案参考图
  - webui/src/components/settings/memory/ProjectDocumentsView.tsx
created_at: 2026-12-03
---

# 项目档案视觉对照

| 参考图中的区域 | 当前问题 | 调整 |
| --- | --- | --- |
| 工作区与档案标题 | 工作区选框独占大半行，标题层级埋在记忆中心 | 将项目选择、刷新和新建合并进档案标题栏 |
| 三项概览 | 活跃容量和篇数挤在一行，归档数缺失 | 分出活跃档案、归档、活跃容量，容量条使用服务器字节数据 |
| 搜索与状态切换 | 搜索、状态分布在两行 | 搜索与状态控件并列，窄屏顺序堆叠 |
| 目录与详情 | 列表项目缺少大小，文档元数据挤到描述中 | 固定宽度目录，正文区独立；修订、摘要、大小和来源集中展示 |
| 新建与编辑 | 编辑替换了正文位置，返回操作弱 | 使用知序现有 Dialog，标题和检索说明并列，来源和 Markdown 分行，保留预览和草稿保护 |

继续使用知序的主题、字体和图标。归档状态、删除确认、键盘焦点与工作区隔离随真实管理流程一起验收。

## 最终验收

真实 Chrome 在 1536 × 960 和 360 × 820 视口完成操作。第一次对照发现移动端标题被操作按钮压窄、弹窗关闭按钮定位到视口右上角。调整后窄屏操作区位于标题下方，浏览器断言编辑弹窗关闭按钮位于弹窗内部。窄屏正文宽度与 360 像素视口一致。

- [桌面档案页](../verifications/assets/2026-12-03-project-documents/project-documents-reference-desktop.png)
- [居中编辑弹窗](../verifications/assets/2026-12-03-project-documents/project-documents-reference-editor.png)
- [窄屏档案详情](../verifications/assets/2026-12-03-project-documents/project-documents-reference-360.png)
