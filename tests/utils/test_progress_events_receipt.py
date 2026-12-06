"""回执字段随 tool_events 结束负载透传，且不影响模型可见文本。"""

from types import SimpleNamespace

from threadkeep.agent.tools.base import ToolResult
from threadkeep.utils.progress_events import build_tool_event_finish_payloads


def _context(result: object, status: str = "ok") -> SimpleNamespace:
    call = SimpleNamespace(id="call-1", name="runtime_memory", arguments={"action": "add"})
    return SimpleNamespace(
        tool_calls=[call],
        tool_results=[result],
        tool_events=[{"status": status}],
    )


def test_receipt_is_forwarded_when_present():
    receipt = {"layer": "runtime", "action": "add", "status": "written", "summary": "回复先给结论"}
    result = ToolResult("Entry added.", receipt=receipt)
    payload = build_tool_event_finish_payloads(_context(result))[0]
    assert payload["phase"] == "end"
    assert payload["result"] == "Entry added."
    assert payload["receipt"] == receipt


def test_receipt_key_is_absent_without_receipt():
    payload = build_tool_event_finish_payloads(_context(ToolResult("ok")))[0]
    assert "receipt" not in payload


def test_error_phase_keeps_failed_receipt():
    receipt = {"layer": "runtime", "action": "add", "status": "failed", "summary": "容量超限"}
    result = ToolResult.error("运行时记忆未写入：容量超限", receipt=receipt)
    payload = build_tool_event_finish_payloads(_context(result, status="error"))[0]
    assert payload["phase"] == "error"
    assert payload["receipt"]["status"] == "failed"
