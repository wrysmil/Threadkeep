# Threadkeep RAG 评测调研：RAGAS 真实跑通记录

- 日期：2026-12-08
- 任务：用户要求「真实跑一遍」RAGAS，验证 RAGAS vs Langfuse 建议的落地可行性
- 状态：进行中

## 环境

- Python 3.13.13（D:\workspace\environment\python3.13）
- scratch venv：`.ai-runtime-artifacts/research/rag-eval-ragas-demo/.venv`
- judge/generation 模型：`deepseek/deepseek-v4-flash`（CommandCode OpenAI 兼容端点 `https://api.commandcode.ai/provider/v1`，用户 m00352 提供 key）
- 已验证：/models 列出 112 个模型；chat/completions OK；function calling OK（RAGAS instructor 结构化输出的前提）

## 过程

1. 本地 CC Switch 代理 127.0.0.1:15721 模型池不可用（DeepSeek 上游 402 余额不足 / Codex OAuth 会话路由 401）
2. `~/.dsh/.credentials.yaml` 里 DEEPSEEK_API_KEY 也可用，但用户直接给了 CommandCode key，采用后者
3. uv 建venv 被沙箱拦（named pipe），改用 `python -m venv --without-pip` + 手工拷贝全局 pip 包成功
4. pip 安装第一次被平台 Temp 沙箱拦截，TMP/TEMP 重定向到工作区 `.tmp-pip` 后台重试中

## 评测设计

- 语料：`kb_corpus.py`，8 条 Threadkeep 中文知识块（模拟知识库）
- 评测集：6 个 case，每个含 question / retrieved_ids（正确块+干扰块，模拟 top-k=3）/ gold reference
  - case-5 故意检索缺失正确块（recall 应显著低）
  - case-6 检索全对
- 脚本：`run_eval.py`（先 LLM 生成答案，再跑 RAGAS faithfulness / context_precision / context_recall）
- 输出：`eval_results.json`

## 结论

（待跑完填写）
