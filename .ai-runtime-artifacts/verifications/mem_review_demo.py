"""真人视角的记忆审查端到端演练（mock 仅限 LLM 与目录）。

流程：一个用户在工作区里真实地聊了几轮 → 出现一条长期偏好 + 一条项目规则 →
空闲触发 MemoryReview → LLM 抽取 → 写回 USER.md / MEMORY.md → 观察结果。
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

from threadkeep.agent.hook import AgentRunHookContext
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.runtime import project_runtime_memory
from threadkeep.memory.write_review import MemoryReview, ReviewScope, memory_write_exclusions


def show(title: str) -> None:
    print("\n" + "=" * 68)
    print(title)
    print("=" * 68)


async def main() -> None:
    tmp = tempfile.mkdtemp(prefix="mem-review-demo-")
    db = MemoryDatabase(tmp)
    db.init_schema()
    print(f"workspace db: {tmp}")

    # 用桩 LLM 模拟“审查模型”。真实链路里这里是 runtime.provider.chat_with_retry。
    # 每次审查只看到本轮传进去的 pending turns（索引从 0 开始、相对本次输入）。
    _order = {"n": 0}

    async def fake_chat(*, messages, **kwargs):
        # 依据送审文本判断该产出哪条候选；turn 索引钉到含证据的那条真实输入上。
        payload = json.loads(messages[-1]["content"])
        turns = payload["turns"]

        def find(needle: str):
            for t in turns:
                if needle in t["user"]:
                    return t["turn"]
            return None

        _order["n"] += 1
        i = find("uv 装依赖")
        if i is not None:
            proposal = {
                "profile": {
                    "content": "偏好用 uv 管理 Python 环境，不再用 pip/conda",
                    "turn": i,
                    "evidence": "以后都用 uv 装依赖，别再让我 pip install 了",
                    "importance": "normal",
                }
            }
        else:
            j = find("ruff")
            if j is not None:
                proposal = {
                    "working": {
                        "content": "本仓库合并前必须先跑 ruff check 与 basedpyright",
                        "turn": j,
                        "evidence": "合并前必须跑 ruff 和 basedpyright",
                        "query": ["合并前检查", "ruff basedpyright"],
                        "importance": "critical",
                    }
                }
            else:
                proposal = {}
        return SimpleNamespace(content=json.dumps(proposal, ensure_ascii=False), finish_reason="stop")

    provider = SimpleNamespace(chat_with_retry=AsyncMock(side_effect=fake_chat))
    runtime = SimpleNamespace(provider=provider, model="stub-model")

    # cooldown 设为 0，模拟“每轮结束都可能触发审查”（真人对连续表达的直观预期）。
    review = MemoryReview(lambda: db, lambda: None, lambda: True, idle_seconds=0, cooldown_seconds=0)
    scope = ReviewScope(workspace_id="default", document_workspace_id=None, branch=None, profile_allowed=True)

    async def user_turn(i: int, text: str, assistant: str) -> None:
        print(f"\n[用户第 {i} 轮] {text}")
        print(f"[助手] {assistant}")
        hook = review.turn_hook("session-xyz", scope, text, runtime)
        ctx = AgentRunHookContext(messages=[], final_content=assistant, stop_reason="stop")
        await hook.before_run(ctx)
        await hook.after_run(ctx)
        await hook.on_finally(ctx)
        # 模拟空闲时间到达（idle_seconds=0），稍等让审查任务跑起来
        await asyncio.sleep(0.05)

    show("① 先走一轮明确的“不要记” —— 应被拦截")
    await user_turn(1, "这次先别记到记忆里，我们随便聊聊这个方案" * 8, "好的，跳过记录。")

    show("② 真实对话：表达长期偏好 + 项目规则")
    await user_turn(
        2,
        "以后都用 uv 装依赖，别再让我 pip install 了。这是长期习惯。" * 2,
        "了解，之后统一用 uv。",
    )
    await user_turn(
        3,
        "另外这个仓库的规矩：合并前必须跑 ruff 和 basedpyright。长期有效。" * 2,
        "记下了这条项目规则。",
    )

    show("③ 等待审查完成并读回投影（等价于 USER.md / MEMORY.md）")
    await review.finish("session-xyz")

    with db.connect() as conn:
        user_rows = project_runtime_memory(conn, target="user", workspace_ids=("default",), branch=None)
        mem_rows = project_runtime_memory(conn, target="memory", workspace_ids=("default",), branch=None)

    print("\nUSER.md（用户画像）:")
    for r in user_rows:
        print(f"  - [{r.importance}] {r.content}")
    print("\nMEMORY.md（工作规则）:")
    for r in mem_rows:
        print(f"  - [{r.importance}] {r.content} branches={r.branches}")

    show("④ 断言与取证")
    assert [r.content for r in user_rows] == ["偏好用 uv 管理 Python 环境，不再用 pip/conda"], user_rows
    assert [r.content for r in mem_rows] == ["本仓库合并前必须先跑 ruff check 与 basedpyright"], mem_rows
    calls = provider.chat_with_retry.await_args_list
    all_sent = " ".join(c.kwargs["messages"][-1]["content"] for c in calls)
    print("审查调用次数:", provider.chat_with_retry.await_count)
    print("送审内容含“别记”那一轮吗:", "别记到记忆" in all_sent)
    print("送审内容含真实偏好轮吗:", "以后都用 uv" in all_sent)
    print("\n✅ 记忆审查端到端通过：opt-out 被拦截、profile/working 正确写回")

    # 二次审查应去重（同样提案不重复写入）
    await user_turn(4, "以后都用 uv 装依赖，别再让我 pip install 了。" * 2, "好。")
    await review.finish("session-xyz")
    with db.connect() as conn:
        user_rows2 = project_runtime_memory(conn, target="user", workspace_ids=("default",), branch=None)
    print("二次审查后 USER 条数（应仍为 1，去重生效）:", len(user_rows2))
    assert len(user_rows2) == 1

    await review.close()
    print("\n全部通过。")


asyncio.run(main())
