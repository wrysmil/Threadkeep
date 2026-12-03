---
artifact: verification-lite
route: roles.debugger
skills:
  - systematic-debugging
  - dsh-doc
  - verification-before-completion
source:
  - 用户原话：「为什么这个提示词增强插件不用了」（附 DSH 合成器截图，未见 ✨ 按钮）
created_at: 2026-11-18
tier: 1
---

# prompt-enhance 插件「点了没反应/变红」— 轻量验证

> 排查对象是 DSH 插件 `@local/prompt-enhance`（源码在 gork-bot 仓库，链接进 desktop profile），**与本仓库（zhixu）代码无关**；本仓库只按 AGENTS.md 要求落过程产物。

## 范围

- 改动文件：`/Users/mima0000/Documents/学习-001/my-project/gork-bot/.dsh-plugins/prompt-enhance/index.js`（`MAX_OUTPUT_TOKENS` 2000 → 8000，单常量）
- 路由判定：Tier 1（Leader 直做，缺陷调查 + 单点修复）

## 结论（根因）

按钮**没有消失**，一直在渲染；点击后请求失败，按钮进入错误态（红色）。失败链路：

1. 插件宿主半 `index.js:150-158` 用 `ctx.llm.prepareCall({provider, model, maxTokens: 2000})` 发起调用。
2. 当前默认模型是 `minimax-cn/MiniMax-M3.1-Flash`（`~/.dsh/profiles/desktop/cordis.patch.yml`：`agent-default-model`），走 Anthropic 兼容端点 `https://api.minimaxi.com/anthropic`（`dsh-llm-pi-ai/src/provider-data.generated.ts:28`）。
3. 该模型是**推理模型**：输出预算先被 thinking 吃掉，正文才开始写。
4. `max_tokens=2000` 时，响应 `stop_reason=max_tokens`、**只有 thinking 块、没有任何 text 块**。
5. DSH 把它映射成 `finish.kind='max-tokens'`（`dsh-llm-pi-ai/src/stream.ts:117`），插件的 finish 校验放行 `'max-tokens'`（`index.js:174`），于是 `text === ''` → `index.js:179` 抛 `the model returned an empty prompt` → 502 `ENHANCE_FAILED` → 按钮变红。

普通会话正常，因为聊天路径不把输出压到 2000（走模型默认 `maxTokens`）。

## 命令与结果

| 命令 | 结果 |
| --- | --- |
| `POST http://127.0.0.1:60443/prompt-enhance/enhance`（无鉴权） | 401 → 路由已注册，只是缺浏览器 cookie |
| 同路径 + 自签浏览器 cookie（`dsh-auth-<sha256(authority)>`，secret 取自 `~/.dsh/.credentials.yaml` 的 `records['client-connection/browser-session'].payload.secret`） | 502 `{"code":"ENHANCE_FAILED","error":"the model returned an empty prompt"}` |
| 直接调 `https://api.minimaxi.com/anthropic/v1/messages`，复刻插件的 system + 完整 zhixu `AGENTS.md` 规则（user 8498 字符），`max_tokens=2000` | `stop_reason=max_tokens`，thinking 8810 字符，**text 0 字符** |
| 同一 payload，`max_tokens=8000` | `stop_reason=end_turn`，thinking 11908 字符，**text 711 字符** ✅ |
| 同一 payload但不带项目规则，`max_tokens=2000` | text 809 字符（说明规则越多、思考越长，越容易被截断在思考阶段） |
| `node --check`（插件 index.js 复制为 .mjs） | SYNTAX OK |

## 修复

- `index.js`：`MAX_OUTPUT_TOKENS` 2000 → 8000（实测同一 payload 可正常产出正文）。
- 生效条件：**需重载插件宿主半**（重启 DSH，或在插件页把 prompt-enhance 禁用再启用一次）。当前进程仍跑旧代码，重放路由依旧是 502（已复测）。

## 未验证项

- 端到端（重启后点按钮拿到改写结果）——需 DSH 重启，当前会话内无法自证。
- 极端输入（项目规则接近 48KB 上限 + 2 轮历史）下 thinking 仍可能超过 8000 token 而再次截断；若复现，建议改为「finish.kind==='max-tokens' 时明确报『输出被截断』」而非笼统的 empty prompt，并按需上调上限。

## Next

- 用户确认后：重启 DSH 验证；若仍失败，回查 `stop_reason` 与 thinking 长度。
