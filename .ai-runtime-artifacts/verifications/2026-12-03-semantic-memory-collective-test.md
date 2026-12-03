---
artifact: verification
route: orchestration.collective-closeout
created_at: 2026-12-03
worktree_id: wt-semantic-memory
verdict: pass_with_existing_baseline_failures
---

# 语义记忆集体验收

在知序 `desktop-app-v2` 主工作区使用临时数据库、独立 Chrome 配置和独立 WebUI 构建目录验证。

| 检查 | 观察结果 |
| --- | --- |
| Python 记忆、评测和 WebUI API 集成 | 2786 通过。最终修改后重新跑了 110 项定向用例，其中包含运行时注入、关系、旧库升级、后台整理、受控评测故障和遗忘不复活。最后简化草稿接线后再跑 18 项相关用例，通过。 |
| 工作台 | 14 通过。语义来源按会话可见范围反查，撤下旧草稿和情节回退。 |
| Agent 正常工具入口 | ToolLoader 经 Registry 注册五个新工具，实调项目保存、召回、关联及精确遗忘。旧工具入口有兼容用例，Dream 维持原工具集合。 |
| HTTP 与 WebSocket | 四条新读 API 无凭证返回 401，凭证下验证项目隔离、关联、实体、非法 limit 和旧路由 404。Chrome 验证三条已有认证变更的真实回执。 |
| 真实浏览器 | 1460 像素桌面图谱与检索，390 像素窄屏无横向溢出。跑通关系详情、围绕节点检索、按实体筛选、存入、编辑、取消忘记和确认忘记。 |
| WebUI 编译、构建与 lint | TypeScript、Vite 构建、改动文件 ESLint 通过。Python 改动文件 Ruff 与 `git diff --check` 通过。 |
| WebUI 全量 | 2193 通过，2 跳过。语言资源结构对齐有 1 个既有失败，在 `dd955c30` 基线重现。 |
| Agent 全量复核 | 合集初跑发现 11 条失败。其中后台整理工具集合已修正并定向验证。其余 10 条在 `dd955c30` 基线重现，涉及历史回放、进度桥接、MCP 重连、会话落盘和 Agent 档案。 |
| Python 严格类型 | 已有诊断在相同基线重现，按改动文件对比无新增诊断。 |

SQLite v4 升级到 v5 后，语义事实、情节行、草稿行和事实来源外键均保留。新增关系支持入边、出边和同权重幂等。浏览器截图位于本次交付输出，样本数据来自独立测试库。

## 复核

参见 [代码与界面复核](../reviews/2026-12-03-semantic-memory-code-review.md)。
