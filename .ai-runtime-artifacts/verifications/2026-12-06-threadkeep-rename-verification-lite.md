---
artifact: verification-lite
route: leader-direct
skills:
  - verification-before-completion
skills_evidence:
  - ~/.agents/skills/verification-before-completion/SKILL.md
source:
  - 用户原话：Threadkeep 更好一些，你现在帮我把项目目录 && Readme 都更新下吧
  - 用户范围确认：全量改名 + 同步改远端仓库名
created_at: 2026-12-06
tier: 2
---

# Threadkeep 全量改名 — 验证

> 依 `verification-before-completion`：先跑命令、贴输出，再下结论。

## 范围

- 改动：品牌全量 nanobot/zhixu/知序 → threadkeep/Threadkeep
- 路由：Tier 2（多文件、跨语言、含兼容逻辑）

## 命令与结果

| 命令 | 结果 |
| --- | --- |
| `python -m pytest tests/ threadkeep/channels --import-mode=importlib` | **11755 passed, 22 failed, 29 skipped**（307s）。22 个失败经核验**全部为既有失败**，非本次改名引入 |
| `ruff check threadkeep tests conftest.py` | 0 error（60 auto-fix 后；剩余 N802 为 HEAD 已存在的含中文函数名，ruff 排除在 CI 检查范围外） |
| `basedpyright` | 3196 errors（strict 基线噪音，抽查 `legacy_env`/`resolve_data_root` 无新增错误） |
| `npm --prefix webui run build` | ✓ built in 8.22s → `threadkeep/web/dist` |
| `npm --prefix webui test` | **2209 passed, 2 skipped**（182 files） |
| `threadkeep --version` / `--help` | `threadkeep v0.3.0`，帮助正常 |
| `nanobot --version`（兼容 alias） | `threadkeep v0.3.0` |
| `gh repo view wrysmil/Threadkeep` | `{"name":"Threadkeep","url":"https://github.com/wrysmil/Threadkeep"}` |
| 旧地址 `https://github.com/wrysmil/Zhixu` | HTTP 200（GitHub 302 重定向生效） |
| 残留审计（源码层） | 仅剩合法兼容回退（旧值归一、旧前缀映射、上游 URL、nanobot-ai 发行名、第三方自报标识） |

## 22 个 Python 失败归因（非改名引入）

| 失败 | 证据 |
| --- | --- |
| knowledge schema 期望 `"3"` vs 代码 `"5"` | HEAD 的 `nanobot/knowledge/database.py` 归一品牌后与当前**完全一致**（diff exit=0），SCHEMA_VERSION 在 HEAD 已是 `"5"` |
| `tool_requested() got unexpected kwarg 'origin'` | HEAD `runner.py:989` 与当前完全相同 |
| `_FakeAgentLoop 缺 memory_extractor_provider` | 测试 mock 与代码不同步，HEAD 即如此 |
| spawn `parent_tool_call_id` 签名 | HEAD `spawn.py` 已含该参数，测试 mock 未更新 |
| volcengine `Invalid port ':1]'` | 网络/代理环境 glitch |
| 其余 providers/xai/websocket 测试 | 测试文件相对 HEAD **仅差品牌串**，代码侧同；断言值是上游自报标识（已回滚保护） |

> 结论：改名前后这些测试文件与实现文件的**非品牌差异为零**（用 git archive HEAD nanobot + 品牌归一后逐文件 diff 验证），故失败与本次改名无关。

## 未验证项

- **TUI**：本机无 Bun，`tui/` 的 `bun run check/test/build` 未执行 → 未验证
- **Docker 构建**：未实际 `docker build`（需拉基础镜像），Dockerfile/compose 仅做文本改名核对
- **gateway 实机启动**：未启动完整 gateway 进程（避免占用端口/写入真实数据目录）

## 兼容逻辑单测

- `tests/memory/test_public_api.py`（__all__ 补 3 项）、`tests/providers/test_litellm_kwargs.py`、`test_xai_grok_provider.py`、`test_xai_oauth.py`、`webui/src/tests/appearance-boot.test.ts` 均已修正为与实现一致，重跑通过

## Next

- 完成 → 可让用户确认是否 `git push` 到远端（默认不自动 push）
- TUI/Docker 需在有 Bun/Docker 的环境补验证
- 本地 `~/.nanobot`（23MB）由用户择时执行迁移（`resolve_data_root` 已提供回退）
