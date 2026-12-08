# -*- coding: utf-8 -*-
"""RAGAS 真实评测脚本：Threadkeep 知识库 RAG 场景。

流程：
1. 用 judge LLM (deepseek-v4-flash via CommandCode) 充当「RAG 生成器」，基于检索到的知识块生成答案
   （模拟真实 RAG 链路的 generation 步骤）；
2. 构造 6 个评测样本：问题 / 检索上下文（含干扰块）/ 参考（gold）答案；
3. 用 RAGAS collections v2 API 真实跑 faithfulness、context_precision、context_recall；
4. 结果落盘 JSON + Markdown 摘要。
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from kb_corpus import CORPUS

import openai
from ragas.llms import llm_factory
from ragas.metrics.collections import (
    ContextPrecisionWithReference,
    ContextRecall,
    Faithfulness,
)

BASE_URL = "https://api.commandcode.ai/provider/v1"
API_KEY = "user_KawzZNQvyQPGSBtdnk6vcCo6yotf2M9b8jueVct6Nt6YpR6NGCmD3sGUYnf2WdcyydS4i6RuUvzHWx2mm4YcYCp"
GEN_MODEL = "deepseek/deepseek-v4.1-flash"
JUDGE_MODEL = "deepseek/deepseek-v4.1-flash"

OUT_DIR = Path(__file__).parent

# ---------------------------------------------------------------------------
# 评测集：question / 检索上下文（正确块 + 干扰块，模拟 top-k=3 检索）/ gold 参考
# ---------------------------------------------------------------------------
EVAL_CASES = [
    {
        "id": "case-1",
        "question": "Threadkeep 的 WebUI 登录密码是从哪里来的？",
        "retrieved_ids": ["kb-002", "kb-001", "kb-005"],  # 干扰: kb-001, kb-005
        "reference": "WebUI 登录密码来自配置文件里 channels.websocket.tokenIssueSecret 字段，该字段为空时回退到 channels.websocket.token。首次启用 WebUI 时会用 secrets.token_urlsafe(32) 自动生成 43 字符密码写入该字段。",
    },
    {
        "id": "case-2",
        "question": "Threadkeep 的消息总线是怎么工作的？",
        "retrieved_ids": ["kb-004", "kb-003", "kb-008"],  # 干扰: kb-003, kb-008
        "reference": "消息总线 MessageBus 位于 threadkeep/bus/queue.py，是异步队列实现。聊天渠道收到外部平台消息后发布 InboundMessage 事件到总线，AgentLoop 消费这些事件并协调回合处理，回复再以 OutboundMessage 事件发回渠道。",
    },
    {
        "id": "case-3",
        "question": "Threadkeep 对 Python 版本和代码风格有什么要求？",
        "retrieved_ids": ["kb-005", "kb-006", "kb-001"],  # 干扰: kb-006, kb-001
        "reference": "Threadkeep 要求 Python 3.11 及以上，全项目基于 asyncio。代码风格是每行 100 字符，用 ruff 做 lint（规则 E、F、I、N、W，忽略 E501），pytest 测试且 asyncio_mode=auto。",
    },
    {
        "id": "case-4",
        "question": "Threadkeep 的记忆是怎么持久化的？",
        "retrieved_ids": ["kb-003", "kb-008", "kb-002"],  # 干扰: kb-008, kb-002
        "reference": "记忆整合用 Dream 两阶段记忆巩固，在 threadkeep/agent/memory.py。会话历史用原子写入加 fsync 保证持久性，崩溃不丢已确认写入的记忆。",
    },
    {
        "id": "case-5",  # 故意掺入一个弱相关检索：只给了网关/工具块，考 recall 应低
        "question": "Threadkeep 桌面端如何定位数据目录？",
        "retrieved_ids": ["kb-001", "kb-006"],  # 干扰: 两个都不含答案；缺少 kb-007
        "reference": "桌面端是 Electron 壳，通过 THREADKEEP_HOME 环境变量定位数据目录，默认值是用户主目录下的 .threadkeep 目录。",
    },
    {
        "id": "case-6",  # 检索全对
        "question": "Threadkeep 网关监听哪个端口？",
        "retrieved_ids": ["kb-001", "kb-002", "kb-004"],
        "reference": "网关默认监听 127.0.0.1:8765 端口，WebUI 与 API 流量都走这个端口，HTTP 侧提供 OpenAI 兼容的 /v1/chat/completions 接口。",
    },
]


async def generate_answer(client, question: str, contexts: list[str]) -> str:
    """用 judge 同款模型模拟 RAG 的生成步骤（忠实/不忠实答案都可能出现）。"""
    ctx_text = "\n\n".join(f"[{i+1}] {c}" for i, c in enumerate(contexts))
    prompt = (
        "你是一个知识库问答助手。只根据下面提供的检索内容回答问题，"
        "不要使用检索内容之外的知识。如果检索内容不足以回答，就基于检索内容做合理推测并明确说明。\n\n"
        f"检索内容：\n{ctx_text}\n\n问题：{question}\n\n请用中文简洁回答（2-4 句）。"
    )
    resp = await client.chat.completions.create(
        model=GEN_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.3,
        max_tokens=400,
    )
    return resp.choices[0].message.content.strip()


async def main():
    client = openai.AsyncOpenAI(base_url=BASE_URL, api_key=API_KEY)
    print(f"[setup] llm_factory(model={JUDGE_MODEL!r}) ...", flush=True)
    judge_llm = llm_factory(JUDGE_MODEL, client=client)

    metrics = {
        "faithfulness": Faithfulness(llm=judge_llm),
        "context_precision": ContextPrecisionWithReference(llm=judge_llm),
        "context_recall": ContextRecall(llm=judge_llm),
    }

    results = []
    for case in EVAL_CASES:
        contexts = [CORPUS[k] for k in case["retrieved_ids"]]
        t0 = time.time()
        answer = await generate_answer(client, case["question"], contexts)
        gen_s = time.time() - t0
        row = {
            "id": case["id"],
            "question": case["question"],
            "retrieved_ids": case["retrieved_ids"],
            "answer": answer,
            "reference": case["reference"],
            "gen_seconds": round(gen_s, 2),
            "scores": {},
        }
        print(f"\n=== {case['id']}: {case['question']} (gen {gen_s:.1f}s)", flush=True)
        print(f"  answer: {answer[:120]}...", flush=True)
        for name, metric in metrics.items():
            try:
                t1 = time.time()
                if name == "faithfulness":
                    r = await metric.ascore(
                        user_input=case["question"],
                        response=answer,
                        retrieved_contexts=contexts,
                    )
                elif name == "context_precision":
                    r = await metric.ascore(
                        user_input=case["question"],
                        reference=case["reference"],
                        retrieved_contexts=contexts,
                    )
                else:  # context_recall
                    r = await metric.ascore(
                        user_input=case["question"],
                        retrieved_contexts=contexts,
                        reference=case["reference"],
                    )
                v = r.value
                row["scores"][name] = None if v != v else round(float(v), 4)  # nan -> None
                print(f"  {name}: {row['scores'][name]} ({time.time()-t1:.1f}s)", flush=True)
            except Exception as e:  # noqa: BLE001
                row["scores"][name] = f"ERROR: {type(e).__name__}: {e}"[:200]
                print(f"  {name}: ERROR {e}", flush=True)
        results.append(row)

    # 汇总
    summary = {}
    for name in metrics:
        vals = [r["scores"][name] for r in results if isinstance(r["scores"][name], float)]
        errs = [r["id"] for r in results if not isinstance(r["scores"][name], float)]
        summary[name] = {
            "mean": round(sum(vals) / len(vals), 4) if vals else None,
            "n_ok": len(vals),
            "errors": errs,
        }

    out = {
        "gen_model": GEN_MODEL,
        "judge_model": JUDGE_MODEL,
        "ragas_version": __import__("ragas").__version__,
        "cases": results,
        "summary": summary,
    }
    (OUT_DIR / "eval_results.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n=== SUMMARY ===")
    for name, s in summary.items():
        print(f"{name}: mean={s['mean']} n_ok={s['n_ok']} errors={s['errors']}")
    print(f"\nsaved -> {OUT_DIR / 'eval_results.json'}")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    asyncio.run(main())
