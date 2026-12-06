import pytest

from threadkeep.agent.hook import AgentHook, AgentHookContext
from threadkeep.agent.tools.base import ToolResult
from threadkeep.agent.tools.execution import execute_tool_calls
from threadkeep.providers.base import ToolCallRequest


class _FailingTools:
    def prepare_call(self, name: str, params: object):
        return None, params, None

    async def execute(self, name: str, params: object) -> ToolResult:
        return ToolResult.error(
            "运行时记忆未写入：容量超限",
            receipt={
                "layer": "runtime",
                "action": "add",
                "status": "failed",
                "summary": "容量超限",
            },
        )


@pytest.mark.asyncio
async def test_failed_tool_keeps_receipt_after_retry_hint():
    results, events = await execute_tool_calls(
        _FailingTools(),
        [ToolCallRequest(id="call-1", name="runtime_memory", arguments={})],
        concurrent=False,
        external_lookup_counts={},
        workspace_violation_counts={},
        hook=AgentHook(),
        context=AgentHookContext(iteration=0, messages=[]),
    )

    assert results[0].is_error
    assert results[0].endswith("[Analyze the error above and try a different approach.]")
    assert results[0].receipt["status"] == "failed"
    assert events[0]["status"] == "error"
