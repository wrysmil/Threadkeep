from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from threadkeep.agent.hook import AgentRunHookContext
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.runtime import apply_runtime_mutation, project_runtime_memory
from threadkeep.memory.write_review import MemoryReview, ReviewScope, memory_write_exclusions


def test_turn_policy_distinguishes_explicit_memory_and_opt_out() -> None:
    assert 'memory_space_remember' in memory_write_exclusions('为什么需要记忆系统？')
    assert 'memory_space_remember' not in memory_write_exclusions('记住我一直用 uv')
    assert 'runtime_memory' in memory_write_exclusions('这次不要记到记忆里，继续分析')
    assert 'document_create' in memory_write_exclusions('Please do not save this conversation to memory')
    assert 'runtime_memory' not in memory_write_exclusions('不要记错版本号')
    for text in ('这条信息不要记住', '这段对话不用保存', '请勿记录这段对话',
                 '请别存进记忆', 'Please don’t remember this.'):
        assert 'runtime_memory' in memory_write_exclusions(text)
        assert 'document_create' in memory_write_exclusions(text)
    assert 'memory_space_remember' in memory_write_exclusions('记住这个设置了吗？')
    assert 'memory_space_remember' not in memory_write_exclusions('请把这条偏好记住')


async def test_idle_review_excludes_opt_out_and_requires_new_activity(tmp_path) -> None:
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    provider = SimpleNamespace(chat_with_retry=AsyncMock(return_value=SimpleNamespace(
        content='{"profile": {"content":"始终使用 uv","evidence":"一直用 uv","turn":4}}',
        finish_reason='stop',
    )))
    runtime = SimpleNamespace(provider=provider, model='test')
    review = MemoryReview(lambda: db, lambda: None, lambda: True, idle_seconds=0)
    scope = ReviewScope('default', None, None)
    async def run_turn(user: str, assistant: str) -> None:
        hook = review.turn_hook('test', scope, user, runtime)
        ctx = AgentRunHookContext(messages=[], final_content=assistant, stop_reason='stop')
        await hook.before_run(ctx)
        await hook.after_run(ctx)
        await hook.on_finally(ctx)

    await run_turn('不要记住私密代号' * 100, '私密代号' * 250)
    await asyncio.sleep(0.01)
    provider.chat_with_retry.assert_not_awaited()
    await run_turn('你好', '你好')
    await asyncio.sleep(0.01)
    provider.chat_with_retry.assert_not_awaited()
    for _ in range(3):
        await run_turn('你好', '你好')
    await run_turn('记住我一直用 uv', '已经确认。')
    await asyncio.sleep(0.05)
    provider.chat_with_retry.assert_awaited_once()
    sent = provider.chat_with_retry.await_args.kwargs['messages']
    assert '私密代号' not in str(sent)
    with db.connect() as conn:
        rows = project_runtime_memory(conn, target='user', workspace_ids=('default',), branch=None)
    assert [row.content for row in rows] == ['始终使用 uv']
    await review.close()


async def test_new_turn_cancels_running_review_before_any_write(tmp_path) -> None:
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def generate(**kwargs):
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
        return SimpleNamespace(content='{"profile":{"content":"始终使用 uv","evidence":"一直用 uv","turn":0}}',
                               finish_reason='stop')

    runtime = SimpleNamespace(provider=SimpleNamespace(chat_with_retry=generate), model='test')
    review = MemoryReview(lambda: db, lambda: None, lambda: True, idle_seconds=0)
    scope = ReviewScope('default', None, None)
    first = review.turn_hook('test', scope, '记住我一直用 uv。' + '上下文' * 70, runtime)
    ctx = AgentRunHookContext(messages=[], final_content='好。', stop_reason='stop',
                              tool_events=[{'name': 'read_file', 'status': 'ok'}] * 5)
    await first.before_run(ctx)
    await first.after_run(ctx)
    await first.on_finally(ctx)
    await asyncio.wait_for(started.wait(), timeout=1)
    next_turn = review.turn_hook('test', scope, '继续', runtime)
    await next_turn.before_run(ctx)
    await asyncio.wait_for(cancelled.wait(), timeout=1)
    await review.close()
    with db.connect() as conn:
        assert not project_runtime_memory(conn, target='user', workspace_ids=('default',), branch=None)


async def test_conflicting_project_destinations_leave_profile_independent(tmp_path) -> None:
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    write_document = MagicMock()
    write_document.search.return_value = {"items": []}
    runtime = SimpleNamespace(provider=SimpleNamespace(chat_with_retry=AsyncMock(
        return_value=SimpleNamespace(finish_reason='stop', content='''{
          "profile":{"content":"默认使用中文", "evidence":"默认使用中文", "turn":0},
          "working":{"content":"默认运行 uv", "evidence":"默认运行 uv", "turn":0},
          "document":{"title":"本地检查", "content":"运行 uv", "evidence":"默认运行 uv", "turn":0}
        }'''))), model='test')
    review = MemoryReview(lambda: db, write_document, lambda: True, idle_seconds=0)
    scope = ReviewScope('project', 'project', 'topic')
    hook = review.turn_hook('test', scope, '记住默认使用中文，项目默认运行 uv。' + '说明' * 100, runtime)
    ctx = AgentRunHookContext(messages=[], final_content='好。', stop_reason='stop',
                              tool_events=[{'name': 'read_file', 'status': 'ok'}] * 5)
    await hook.before_run(ctx)
    await hook.after_run(ctx)
    await review.finish('test')
    write_document.create.assert_not_called()
    with db.connect() as conn:
        profile = project_runtime_memory(conn, target='user', workspace_ids=('default',), branch=None)
        assert [row.content for row in profile] == ['默认使用中文']
        assert not project_runtime_memory(conn, target='memory', workspace_ids=('project',), branch=None)
    await review.close()


async def test_review_keeps_working_rule_in_captured_branch_and_workspace(tmp_path) -> None:
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    runtime = SimpleNamespace(provider=SimpleNamespace(chat_with_retry=AsyncMock(
        return_value=SimpleNamespace(finish_reason='stop', content='''{
          "working":{"content":"默认使用 uv", "evidence":"仅在当前分支默认使用 uv", "turn":0, "branch_only":true}
        }'''))), model='test')
    review = MemoryReview(lambda: db, lambda: None, lambda: True, idle_seconds=0)
    hook = review.turn_hook('test', ReviewScope('project-a', None, 'topic'),
                            '仅在当前分支默认使用 uv。' + '说明' * 100, runtime)
    ctx = AgentRunHookContext(messages=[], final_content='好。', stop_reason='stop',
                              tool_events=[{'name': 'read_file', 'status': 'ok'}] * 5)
    await hook.before_run(ctx)
    await hook.after_run(ctx)
    await review.finish('test')
    with db.connect() as conn:
        right_branch = project_runtime_memory(conn, target='memory', workspace_ids=('project-a',), branch='topic')
        assert [row.content for row in right_branch] == ['默认使用 uv']
        assert not project_runtime_memory(conn, target='memory', workspace_ids=('project-a',), branch='main')
        assert not project_runtime_memory(conn, target='memory', workspace_ids=('default', 'project-b'), branch='topic')
    await review.close()


async def test_natural_correction_rewrites_the_existing_profile(tmp_path) -> None:
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    old = (
        "每周复盘标题格式（长期偏好，跨工作区通用）：标题固定以「琥珀周笺」开头，"
        "后接日期。"
    )
    with db.connect() as conn:
        apply_runtime_mutation(
            conn, {"action": "add", "content": old}, target="user", workspace_id="default",
        )
    text = (
        f"旧条目完整原文是：{old} 纠正：现在把旧前缀「琥珀周笺」改成"
        "「白榆周笺」，旧值作废，以后一直使用新值。"
    )
    provider = SimpleNamespace(chat_with_retry=AsyncMock(return_value=SimpleNamespace(
        content=json.dumps({
            "profile": {
                "content": old.replace("琥珀周笺", "白榆周笺"),
                "evidence": text,
                "turn": 0,
                "replaces": old,
            },
        }, ensure_ascii=False),
        finish_reason="stop",
    )))
    runtime = SimpleNamespace(provider=provider, model="test")
    review = MemoryReview(lambda: db, lambda: None, lambda: True, idle_seconds=0)
    hook = review.turn_hook("test", ReviewScope("default", None, None), text, runtime)
    ctx = AgentRunHookContext(messages=[], final_content="已更新。", stop_reason="stop")
    await hook.before_run(ctx)
    await hook.after_run(ctx)
    await review.finish("test")

    with db.connect() as conn:
        rows = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None,
        )
    assert [row.content for row in rows] == [old.replace("琥珀周笺", "白榆周笺")]
    await review.close()


async def test_explicit_long_term_turn_reviews_even_when_foreground_tools_are_disabled(
    tmp_path,
) -> None:
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    provider = SimpleNamespace(chat_with_retry=AsyncMock(return_value=SimpleNamespace(
        content='''{
          "working":[{
            "content":"合并前运行银杏对照",
            "evidence":"长期团队开发规则",
            "turn":0,
            "query":["银杏对照","合并前"]
          }]
        }''',
        finish_reason='stop',
    )))
    runtime = SimpleNamespace(provider=provider, model='test')
    review = MemoryReview(lambda: db, lambda: None, lambda: True, idle_seconds=0)
    scope = ReviewScope('project-a', None, 'topic')
    text = (
        '只在当前项目中，我确认一条长期团队开发规则：合并前运行银杏对照。'
        '这是项目正式开发规范，长期有效。请只用文字确认，不调用工具。'
    )
    hook = review.turn_hook('test', scope, text, runtime)
    ctx = AgentRunHookContext(messages=[], final_content='收到。', stop_reason='stop')
    await hook.before_run(ctx)
    await hook.after_run(ctx)
    await review.finish('test')

    provider.chat_with_retry.assert_awaited_once()
    with db.connect() as conn:
        rows = project_runtime_memory(
            conn, target='memory', workspace_ids=('project-a',), branch='topic',
        )
    assert [row.content for row in rows] == ['合并前运行银杏对照']
    await review.close()


def test_opt_out_covers_adverb_before_negative() -> None:
    """口语里副词插在否定词前（“先别/暂时不要”）也要判为不记。"""
    for text in (
        '这次先别记到记忆里，我们随便聊聊',
        '先别记到记忆里',
        '这次暂时不要记住',
        '请你先别把我说的记到记忆里',
    ):
        assert 'runtime_memory' in memory_write_exclusions(text), text
    # 不含记忆动词的“先别/先”不该误判为 opt-out
    for text in ('先别说这么多，直接给结论', '我们先跑测试', '别先急着改'):
        assert 'runtime_memory' not in memory_write_exclusions(text), text
