---
artifact: review
route: orchestration:dispatcher-workflow -> batch-closeout
skills:
  - security-and-hardening
source:
  - .ai-runtime-artifacts/plans/2026-12-04-memory-write-receipt-plan.md
created_at: 2026-12-04
batch_id: GROUP-5
worktree_id: wt-2026-12-04-memory-write-receipt
worktree_path: D:/studyspace/project/.harness-worktrees/Zhixu/wt-2026-12-04-memory-write-receipt
reviewer_instance: wu_review_security
verdict: APPROVE
---

# 记忆写入回执 — 安全审查

## 范围

- `git diff 4be0b1c8..13501fd4`，25 个文件，+1070/-37。

## 结论

无 P0 / P1。鉴权、工作区可见性、前端渲染未发现问题。

## P2 与处理

| 发现 | 处理 |
| --- | --- |
| `_git_branch` 每次工作台轮询都执行 `git -C <path>`，可对任意本地/UNC 路径做存在性与分支探测 | 未发现命令注入；已增加 30 秒 TTL 缓存，降低重复子进程调用。路径来源仍为 session metadata，建议后续复用统一 scope 校验 |
| git 异常时 `branch=None` 会 fail-open 展示全部分支规则 | 与规格「解析失败按无分支限制处理」一致，保留现状并记录 |
| 回执 summary 携带记忆正文并随 toolEvents 持久化 | 属当前规格的摘要设计；如需脱敏应改为只传 ID/长度，记录为后续加固 |
| 工作台投影宽泛 `except Exception` 会掩盖未来权限错误 | 当前 HTTP 鉴权在 try 之前，401 不会被吞；记录为后续加固 |

## 正向确认

- `/workbench` 先校验 token 与 session key；工作区用 `memory_visibility_ids` 投影，SQL 参数化。
- 前端回执与工作台均以 React 文本节点渲染，无 `dangerouslySetInnerHTML`，未从回执构造链接。
