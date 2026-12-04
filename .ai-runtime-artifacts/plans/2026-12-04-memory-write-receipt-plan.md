---
artifact: implementation-plan
route: superpowers:brainstorming -> superpowers:writing-plans
skills:
  - brainstorming
  - writing-plans
skills_evidence:
  - harness-kit/.agents/skills/brainstorming/SKILL.md
  - harness-kit/.agents/skills/writing-plans/SKILL.md
dispatch: .ai-runtime-artifacts/plans/2026-12-04-memory-write-receipt-dispatch.md
source:
  - .ai-runtime-artifacts/specs/2026-12-03-memory-write-receipt-spec.md
  - .ai-runtime-artifacts/stack/2026-12-03-memory-write-receipt-stack.md
  - AGENTS.md
  - harness-kit/core/routing.md
created_at: 2026-12-04
status: draft
approved: false
---

# 记忆写入回执 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: 用户单独确认「开始实现」后走 Harness `orchestration`，按同 stem 的 `*-dispatch.md` 派发；不要用平台原生 plan 工具。步骤用 `- [ ]` 勾选跟踪。

**Goal:** 让每次记忆写入在回合底部产生「本回合记忆 · 写入 N」回执，并让工作台「记忆」页签同时展示运行时记忆。

**Architecture:** 后端给 `ToolResult` 增加可选结构化 `receipt`，由各记忆写工具填充，随现有 `tool_events` 结束负载透传并落 transcript；前端按 `call_id` 聚合渲染回执条，旧数据按工具名降级。工作台侧新增一个只读投影操作，按会话工作区与分支读取 `runtime_memory`，与现有长期记忆并列展示。

**Tech Stack:** Python 3.11+ / asyncio、SQLite、React 18.3.1、TypeScript 5.7.2、Vite 5.4.11、Vitest 2.1.8、pytest。不新增三方依赖。

---

## 文件结构

| 文件 | 职责 |
| --- | --- |
| `nanobot/agent/tools/base.py` | `ToolResult` 承载可选 `receipt`（回执契约） |
| `nanobot/utils/progress_events.py` | 结束负载透传 `receipt`（仅有值时才加键） |
| `nanobot/agent/tools/runtime_memory.py` | 运行时记忆写/替换/删除回执 |
| `nanobot/agent/tools/memory_admin.py` | 语义记忆写/删/遗忘回执 |
| `nanobot/agent/tools/project_documents.py` | 项目文档创建/更新/归档回执 |
| `nanobot/webui/memory_api.py` | 新增按会话作用域投影运行时记忆的只读 payload |
| `nanobot/webui/memory_routes.py`、`nanobot/webui/gateway_services.py` | 装配新操作 |
| `nanobot/webui/session_workbench.py` | 快照合并运行时记忆条目 |
| `webui/src/lib/types.ts` | `ToolProgressEvent.receipt` 类型 |
| `webui/src/lib/memory-receipts.ts`（新增） | 回执聚合与旧数据降级解析 |
| `webui/src/components/thread/MemoryReceiptBar.tsx`（新增） | 回执条 UI |
| `webui/src/components/thread/ThreadMessages.tsx` | 挂载回执条 |
| `webui/src/components/thread/activity/generic-tool-model.ts` | 写类工具归入记忆写入家族并补中文文案 |
| `webui/src/components/workbench/session-workbench-api.ts`、`workbench-context.tsx` | 运行时记忆卡片与校验 |

---

### Task 1: 回执契约（ToolResult + tool_events 透传）

**Files:**
- Modify: `nanobot/agent/tools/base.py:144`
- Modify: `nanobot/utils/progress_events.py:116`
- Test: `tests/utils/test_progress_events_receipt.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
"""回执字段随 tool_events 结束负载透传，且不影响模型可见文本。"""

from types import SimpleNamespace

from nanobot.agent.tools.base import ToolResult
from nanobot.utils.progress_events import build_tool_event_finish_payloads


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
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/utils/test_progress_events_receipt.py -v`
Expected: FAIL，报 `TypeError: __new__() got an unexpected keyword argument 'receipt'`

- [ ] **Step 3: 给 ToolResult 增加 receipt**

把 `nanobot/agent/tools/base.py` 的 `ToolResult` 换成：

```python
class ToolResult(str):
    """String-compatible tool output with structured status."""

    is_error: bool
    receipt: dict[str, Any] | None

    def __new__(
        cls,
        content: str,
        *,
        is_error: bool = False,
        receipt: dict[str, Any] | None = None,
    ) -> "ToolResult":
        obj = str.__new__(cls, content)
        obj.is_error = is_error
        obj.receipt = receipt
        return obj

    @classmethod
    def error(
        cls, content: str, *, receipt: dict[str, Any] | None = None
    ) -> "ToolResult":
        return cls(content, is_error=True, receipt=receipt)
```

- [ ] **Step 4: 结束负载透传 receipt**

在 `nanobot/utils/progress_events.py` 的 `build_tool_event_finish_payloads` 里，`payload = {...}` 之后、`if phase == "error":` 之前插入：

```python
        receipt = getattr(result, "receipt", None)
        if isinstance(receipt, dict):
            payload["receipt"] = receipt
```

只有存在回执时才加键，保证既有严格相等断言不受影响。

- [ ] **Step 5: 运行测试确认通过**

Run: `pytest tests/utils/test_progress_events_receipt.py tests/agent/test_runner_progress_deltas.py -v`
Expected: PASS（含既有的 `progress_events[-1] == {...}` 严格相等断言）

- [ ] **Step 6: 提交**

```bash
git add nanobot/agent/tools/base.py nanobot/utils/progress_events.py tests/utils/test_progress_events_receipt.py
git commit -m "feat(memory): 工具结果承载结构化记忆回执"
```

---

### Task 2: 运行时记忆回执

**Files:**
- Modify: `nanobot/agent/tools/runtime_memory.py:85`
- Test: `tests/memory/test_runtime_memory_tool.py`

- [ ] **Step 1: 写失败测试**

追加到 `tests/memory/test_runtime_memory_tool.py` 末尾：

```python
async def test_add_attaches_written_receipt(database):
    result = await _run(_tool(database), action="add", target="user", content="回复先给结论")
    assert not result.is_error
    receipt = result.receipt
    assert receipt is not None
    assert receipt["layer"] == "runtime"
    assert receipt["action"] == "add"
    assert receipt["status"] == "written"
    assert receipt["summary"] == "回复先给结论"
    assert receipt["target"] == "user"
    assert receipt["memory_id"]


async def test_remove_attaches_removed_summary(database):
    tool = _tool(database)
    await _run(tool, action="add", target="memory", content="旧规则")
    result = await _run(tool, action="remove", target="memory", old_text="旧规则")
    assert result.receipt["status"] == "written"
    assert result.receipt["summary"] == "旧规则"


async def test_failed_write_attaches_failed_receipt(database):
    result = await _run(_tool(database), action="add", target="user")
    assert result.is_error
    assert result.receipt["status"] == "failed"
    assert result.receipt["summary"]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/memory/test_runtime_memory_tool.py -v`
Expected: FAIL，`AttributeError: 'str' object has no attribute 'receipt'` 或断言 `receipt is not None` 失败

- [ ] **Step 3: 实现回执构造**

在 `nanobot/agent/tools/runtime_memory.py` 的 import 之后加入模块级函数：

```python
def _memory_receipt(
    *,
    action: str,
    target: str,
    workspace_id: str,
    status: str,
    summary: str,
    memory_id: str | None = None,
) -> dict[str, Any]:
    return {
        "layer": "runtime",
        "action": action,
        "status": status,
        "summary": summary[:120],
        "target": target,
        "memory_id": memory_id,
        "workspace_id": workspace_id,
    }
```

- [ ] **Step 4: 填充成功与失败回执**

把 `execute` 里的失败分支与成功返回改成：

```python
        except RuntimeMemoryError as exc:
            return ToolResult.error(
                f"运行时记忆未写入：{exc}",
                receipt=_memory_receipt(
                    action=action,
                    target=target,
                    workspace_id=workspace_id,
                    status="failed",
                    summary=str(exc),
                ),
            )
        summary = (
            receipt.get("added")
            or (receipt.get("replaced") or {}).get("to")
            or receipt.get("removed")
            or ""
        )
        entry = receipt.get("entry") or {}
        return ToolResult(
            json.dumps(receipt, ensure_ascii=False),
            receipt=_memory_receipt(
                action=action,
                target=target,
                workspace_id=workspace_id,
                status="written",
                summary=str(summary),
                memory_id=entry.get("id"),
            ),
        )
```

`workspace_id` 来自既有的 `workspace_id, branch = self._get_scope()`，不要重新解析。

- [ ] **Step 5: 运行测试确认通过**

Run: `pytest tests/memory/test_runtime_memory_tool.py -v`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add nanobot/agent/tools/runtime_memory.py tests/memory/test_runtime_memory_tool.py
git commit -m "feat(memory): 运行时记忆写入附带回执"
```

---

### Task 3: 语义记忆写 / 删 / 遗忘回执

**Files:**
- Modify: `nanobot/agent/tools/memory_admin.py:182`
- Test: `tests/agent/test_semantic_memory_tools.py`

- [ ] **Step 1: 写失败测试**

追加到 `tests/agent/test_semantic_memory_tools.py` 末尾：

```python
@pytest.mark.asyncio
async def test_remember_attaches_written_then_unchanged_receipt(services):
    tool = MemoryRememberTool(services)
    first = await tool.execute(content="用户偏好简洁回复", type="preference")
    second = await tool.execute(content="用户偏好简洁回复", type="preference")
    assert first.receipt["layer"] == "semantic"
    assert first.receipt["status"] == "written"
    assert first.receipt["summary"] == "用户偏好简洁回复"
    assert second.receipt["status"] == "unchanged"


@pytest.mark.asyncio
async def test_forget_preview_and_apply_receipts(services):
    memory = _seed(services)
    tool = MemoryForgetTool(services)
    preview = await tool.execute(id=memory.id)
    assert preview.receipt["status"] == "skipped"
    token = preview.split("confirm_token=", 1)[1].strip()
    result = await tool.execute(id=memory.id, confirm_token=token)
    assert result.receipt["status"] == "written"
    assert result.receipt["memory_id"] == memory.id
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/agent/test_semantic_memory_tools.py -v`
Expected: FAIL，`'str' object has no attribute 'receipt'`

- [ ] **Step 3: 基类增加回执构造**

在 `nanobot/agent/tools/memory_admin.py` 的 `_MemoryAdminBase` 里，`_fail` 之前加入：

```python
    def _receipt(
        self,
        *,
        action: str,
        status: str,
        summary: str,
        memory_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "layer": "semantic",
            "action": action,
            "status": status,
            "summary": summary[:120],
            "target": None,
            "memory_id": memory_id,
            "workspace_id": None,
        }

    def _fail(self, message: str, *, action: str = "write") -> ToolResult:
        return ToolResult.error(
            f"记忆操作失败：{message}",
            receipt=self._receipt(action=action, status="failed", summary=message),
        )
```

原来的 `_fail` 实现整段替换掉。

- [ ] **Step 4: 写工具按 outcome 填充回执**

把 `AddMemoryTool.execute` 结尾的 `return self._describe(kind, reason, memory_type.value)` 换成：

```python
        status = {
            "added": "written",
            "updated": "written",
            "unchanged": "unchanged",
            "suppressed": "skipped",
        }.get(kind, "failed")
        return ToolResult(
            self._describe(kind, reason, memory_type.value),
            receipt=self._receipt(
                action="add",
                status=status,
                summary=content,
                memory_id=outcome.memory_id if outcome is not None else None,
            ),
        )
```

`memory_space_remember` 继承同一实现，自动获得回执。

- [ ] **Step 5: 删除与遗忘填充回执**

`MemoryDeleteTool._preview` 结尾改成：

```python
        return ToolResult(
            "\n".join(lines),
            receipt=self._receipt(
                action="remove",
                status="skipped",
                summary=f"预览删除 {len(matches)} 条记忆，待确认",
            ),
        )
```

`MemoryDeleteTool._apply_delete` 结尾改成：

```python
        return ToolResult(
            f"已删除 {deleted} 条记忆。MEMORY.md / USER.md 已同步更新。",
            receipt=self._receipt(
                action="remove",
                status="written" if deleted else "skipped",
                summary=f"删除 {deleted} 条记忆",
            ),
        )
```

`MemoryForgetTool.execute` 里预览分支改成：

```python
                if not confirm_token:
                    return ToolResult(
                        f"将遗忘记忆 [{memory.type.value}] {memory.content}\n"
                        f"memory_id={memory.id}\nconfirm_token={token}",
                        receipt=self._receipt(
                            action="remove", status="skipped", summary=memory.content
                        ),
                    )
```

结尾的 `return "已遗忘该记忆。"` 改成：

```python
        return ToolResult(
            "已遗忘该记忆。",
            receipt=self._receipt(
                action="remove",
                status="written",
                summary=memory.content,
                memory_id=memory_id,
            ),
        )
```

其余 `ToolResult.error("拒绝遗忘：...")` 分支保持原样，由前端按 `phase == "error"` 降级成失败回执。

- [ ] **Step 6: 运行测试确认通过**

Run: `pytest tests/agent/test_semantic_memory_tools.py -v`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add nanobot/agent/tools/memory_admin.py tests/agent/test_semantic_memory_tools.py
git commit -m "feat(memory): 语义记忆写入与遗忘附带回执"
```

---

### Task 4: 项目文档回执

**Files:**
- Modify: `nanobot/agent/tools/project_documents.py:86`
- Test: `tests/agent/tools/test_project_documents.py`

- [ ] **Step 1: 写失败测试**

追加到 `tests/agent/tools/test_project_documents.py` 末尾。该文件的 `_tool(...)` 返回 `(tool, service)` 元组，且创建前必须在同一 `ctx` 里先完成一次完整搜索（否则报 `SEARCH_REQUIRED`）：

```python
@pytest.mark.asyncio
async def test_create_attaches_document_receipt():
    create, service = _tool(kind="create")
    search, _ = _tool(service=service, kind="search")
    ctx = _ctx()
    await _run(search, ctx=ctx, query="网关")
    created = await _run(create, ctx=ctx, title="网关", content="# 启动网关")
    assert not created.is_error
    assert created.receipt["layer"] == "document"
    assert created.receipt["action"] == "create"
    assert created.receipt["status"] == "written"
    assert created.receipt["memory_id"] == "d2"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/agent/tools/test_project_documents.py -v`
Expected: FAIL，`'str' object has no attribute 'receipt'`

- [ ] **Step 3: 在 `_call` 统一附加回执**

在 `nanobot/agent/tools/project_documents.py` 的模块级 `_error` 之后加入：

```python
def _document_receipt(method: str, result: dict[str, Any]) -> dict[str, Any]:
    outcome = str(result.get("outcome") or "")
    document = result.get("document") or {}
    summary = str(document.get("title") or document.get("id") or f"{method} 项目文档")
    return {
        "layer": "document",
        "action": method,
        "status": "unchanged" if outcome == "unchanged" else "written",
        "summary": summary[:120],
        "target": None,
        "memory_id": document.get("id"),
        "workspace_id": None,
    }
```

把 `_call` 的成功返回改成：

```python
        return ToolResult(
            json.dumps(result, ensure_ascii=False),
            receipt=_document_receipt(method, result),
        )
```

失败分支（`_error(...)`）保持原样，由前端按 `phase == "error"` 降级。

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/agent/tools/test_project_documents.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add nanobot/agent/tools/project_documents.py tests/agent/tools/test_project_documents.py
git commit -m "feat(memory): 项目文档写入附带回执"
```

---

### Task 5: 工作台读取运行时记忆（后端）

**Files:**
- Modify: `nanobot/webui/memory_api.py`
- Modify: `nanobot/webui/memory_routes.py:32`
- Modify: `nanobot/webui/gateway_services.py:232`
- Modify: `nanobot/webui/session_workbench.py:232`
- Test: `tests/webui/test_session_workbench.py`

- [ ] **Step 1: 写失败测试**

追加到 `tests/webui/test_session_workbench.py` 末尾：

```python
def test_workbench_projects_runtime_memory_for_session_scope(tmp_path):
    from nanobot.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    memory = SimpleNamespace(
        list_memories_by_session=MagicMock(return_value={"items": []}),
        runtime_memory_for_session=MagicMock(return_value={
            "profile": [{"id": "u1", "content": "回复先给结论", "importance": "critical",
                         "workspace_id": "default", "branches": [], "updated_at": "now"}],
            "rules": [{"id": "r1", "content": "合并前跑回归", "importance": "normal",
                       "workspace_id": "default", "branches": ["main"], "updated_at": "now"}],
        }),
    )
    result = session_workbench_payload(session, memory_operations=memory)
    runtime_items = [row for row in result["memories"] if row["kind"] == "working"]
    assert [row["source"] for row in runtime_items] == [
        "runtime_memory:user", "runtime_memory:memory",
    ]
    assert runtime_items[0]["importance"] == "critical"
    assert runtime_items[1]["branches"] == ["main"]
    assert all(row["persisted"] for row in runtime_items)
    memory.runtime_memory_for_session.assert_called_once_with(
        workspace_ids=("default",), branch=None, limit=20,
    )


def test_workbench_runtime_memory_unavailable_is_reported(tmp_path):
    from nanobot.webui.session_workbench import session_workbench_payload

    session = SessionManager(tmp_path).get_or_create("websocket:a")
    memory = SimpleNamespace(list_memories_by_session=MagicMock(return_value={"items": []}))
    result = session_workbench_payload(session, memory_operations=memory)
    assert result["memories"] == []
    assert "runtime_memory_unavailable" in result["limitations"]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/webui/test_session_workbench.py -v`
Expected: FAIL，`runtime_items == []`（后端尚未读取运行时记忆）

- [ ] **Step 3: 新增只读投影 payload**

在 `nanobot/webui/memory_api.py` 的 `runtime_memory_list_payload` 之后加入：

```python
def runtime_memory_for_session_payload(
    services: MemoryServices,
    *,
    workspace_ids: Sequence[str],
    branch: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """工作台用：按会话作用域投影运行时记忆（只读，不改修订号）。"""
    from nanobot.memory.runtime import project_runtime_memory

    with services.database.connect() as conn:
        profile = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None
        )
        rules = project_runtime_memory(
            conn, target="memory", workspace_ids=tuple(workspace_ids), branch=branch
        )
    return {
        "profile": [runtime_memory_payload(row) for row in profile[-limit:]],
        "rules": [runtime_memory_payload(row) for row in rules[-limit:]],
    }
```

- [ ] **Step 4: 装配新操作**

在 `nanobot/webui/memory_routes.py` 的 `MemorySettingsOperations` 里，`runtime_memory_delete` 之后加入：

```python
    #: 工作台用：按会话作用域投影运行时记忆（只读）。默认 None 保持旧替身可用。
    runtime_memory_for_session: Callable[..., dict[str, Any]] | None = None
```

在 `nanobot/webui/gateway_services.py` 的 `MemorySettingsOperations(...)` 里，`runtime_memory_delete=...` 之后加入：

```python
        runtime_memory_for_session=partial(
            memory_api.runtime_memory_for_session_payload, services
        ),
```

- [ ] **Step 5: 快照合并运行时记忆**

在 `nanobot/webui/session_workbench.py` 里，`_observed_tools` 之前加入两个模块级辅助：

```python
def _session_project_path(session: Session) -> str | None:
    metadata = getattr(session, "metadata", None)
    scope = metadata.get("workspace_scope") if isinstance(metadata, dict) else None
    project_path = scope.get("project_path") if isinstance(scope, dict) else None
    return project_path if isinstance(project_path, str) and project_path.strip() else None


def _git_branch(path: str | None) -> str | None:
    if not path:
        return None
    try:
        import subprocess

        result = subprocess.run(
            ["git", "-C", path, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except Exception:
        return None
    name = result.stdout.strip()
    if result.returncode != 0 or not name or name == "HEAD":
        return None
    return name
```

把长期记忆那段里的 `seen: set[str] = set()` 提到 `memories: list[dict[str, Any]] = []` 之后，并在其后面追加运行时记忆读取：

```python
    runtime_reader = getattr(memory_operations, "runtime_memory_for_session", None)
    if runtime_reader is None:
        limitations.append("runtime_memory_unavailable")
    else:
        try:
            projection = runtime_reader(
                workspace_ids=memory_visibility_ids(session_memory_workspace_id(session)),
                branch=_git_branch(_session_project_path(session)),
                limit=20,
            )
            for key, source in (
                ("profile", "runtime_memory:user"),
                ("rules", "runtime_memory:memory"),
            ):
                for row in _rows(projection.get(key), 20):
                    content = _text(row.get("content"))
                    memory_id = _text(row.get("id"), 100)
                    if not content or not memory_id or memory_id in seen:
                        continue
                    seen.add(memory_id)
                    row_workspace = _text(row.get("workspace_id"), 64) or "default"
                    memories.append({
                        "id": memory_id,
                        "kind": "working",
                        "title": content[:80],
                        "content": content,
                        "source": source,
                        "updated_at": _text(row.get("updated_at"), 80) or None,
                        "persisted": True,
                        "workspace_id": row_workspace,
                        "is_global": row_workspace == "default",
                        "importance": _text(row.get("importance"), 20) or None,
                        "branches": [str(item) for item in (row.get("branches") or [])][:8],
                    })
        except Exception:
            unavailable("runtime_memory")
```

用 `getattr` 取操作，兼容既有 `SimpleNamespace` 测试替身与旧接线。

- [ ] **Step 6: 运行测试确认通过**

Run: `pytest tests/webui/test_session_workbench.py -v`
Expected: PASS（含既有的 `list_memories_by_session.assert_called_once_with(...)` 与 `[m["kind"] for m in result["memories"]] == ["long_term"]` 断言）

- [ ] **Step 7: 提交**

```bash
git add nanobot/webui/memory_api.py nanobot/webui/memory_routes.py nanobot/webui/gateway_services.py nanobot/webui/session_workbench.py tests/webui/test_session_workbench.py
git commit -m "feat(webui): 工作台快照加入运行时记忆投影"
```

---

### Task 6: 前端回执类型与聚合

**Files:**
- Modify: `webui/src/lib/types.ts:369`
- Create: `webui/src/lib/memory-receipts.ts`
- Test: `webui/src/tests/memory-receipts.test.ts`（新建）

- [ ] **Step 1: 写失败测试**

```ts
import { describe, expect, it } from "vitest";

import { buildMemoryReceipts, countWrittenReceipts } from "@/lib/memory-receipts";
import type { UIMessage } from "@/lib/types";

function message(toolEvents: UIMessage["toolEvents"]): UIMessage {
  return { id: "m1", role: "assistant", content: "", createdAt: 0, kind: "trace", toolEvents };
}

describe("buildMemoryReceipts", () => {
  it("aggregates structured receipts and dedupes by call id", () => {
    const items = buildMemoryReceipts([
      message([
        { phase: "start", call_id: "c1", name: "runtime_memory", arguments: {} },
        {
          phase: "end",
          call_id: "c1",
          name: "runtime_memory",
          arguments: { action: "add", target: "user", content: "回复先给结论" },
          receipt: { layer: "runtime", action: "add", status: "written", summary: "回复先给结论" },
        },
        {
          phase: "end",
          call_id: "c2",
          name: "memory_space_remember",
          arguments: { content: "偏好简洁" },
          receipt: { layer: "semantic", action: "add", status: "unchanged", summary: "偏好简洁" },
        },
      ]),
    ]);
    expect(items.map((item) => item.callId)).toEqual(["c1", "c2"]);
    expect(countWrittenReceipts(items)).toBe(1);
  });

  it("falls back to text parsing for legacy transcripts", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "end",
          call_id: "c3",
          name: "add_memory",
          arguments: { content: "用户偏好简洁" },
          result: "已记住（新增一条 preference 记忆），MEMORY.md / USER.md 已同步。",
        },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].status).toBe("written");
    expect(items[0].summary).toBe("用户偏好简洁");
  });

  it("marks failed calls and ignores non-memory tools", () => {
    const items = buildMemoryReceipts([
      message([
        { phase: "error", call_id: "c4", name: "runtime_memory", arguments: {}, error: "容量超限" },
        { phase: "end", call_id: "c5", name: "read_file", arguments: { path: "a.txt" }, result: "ok" },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].status).toBe("failed");
    expect(items[0].summary).toContain("容量超限");
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd webui && bun run test -- src/tests/memory-receipts.test.ts`
Expected: FAIL，`Failed to resolve import "@/lib/memory-receipts"`

- [ ] **Step 3: 增加 receipt 类型**

在 `webui/src/lib/types.ts` 的 `ToolProgressEvent` 之前加入：

```ts
export interface MemoryReceipt {
  layer: "runtime" | "semantic" | "document";
  action: string;
  status: "written" | "unchanged" | "skipped" | "failed";
  summary: string;
  target?: string | null;
  memory_id?: string | null;
  workspace_id?: string | null;
}
```

并在 `ToolProgressEvent` 里 `embeds?: unknown[];` 之后加入：

```ts
  receipt?: MemoryReceipt;
```

- [ ] **Step 4: 实现聚合与降级**

新建 `webui/src/lib/memory-receipts.ts`：

```ts
import type { MemoryReceipt, ToolProgressEvent, UIMessage } from "@/lib/types";

export interface MemoryReceiptItem extends MemoryReceipt {
  callId: string;
  tool: string;
}

const MEMORY_WRITE_TOOLS = new Set([
  "runtime_memory",
  "add_memory",
  "memory_space_remember",
  "memory_delete",
  "memory_space_forget",
  "document_create",
  "document_manage",
]);
const LAYERS = new Set<string>(["runtime", "semantic", "document"]);
const STATUSES = new Set<string>(["written", "unchanged", "skipped", "failed"]);

function layerForTool(tool: string): MemoryReceipt["layer"] {
  if (tool.startsWith("document_")) return "document";
  if (tool === "runtime_memory") return "runtime";
  return "semantic";
}

function structuredReceipt(event: ToolProgressEvent): MemoryReceipt | null {
  const receipt = event.receipt;
  if (!receipt || typeof receipt !== "object") return null;
  if (!LAYERS.has(receipt.layer) || !STATUSES.has(receipt.status)) return null;
  if (typeof receipt.summary !== "string" || !receipt.summary.trim()) return null;
  return receipt;
}

function fallbackReceipt(event: ToolProgressEvent, tool: string): MemoryReceipt | null {
  const layer = layerForTool(tool);
  if (event.phase === "error") {
    const message = typeof event.error === "string" ? event.error : "写入失败";
    return { layer, action: "write", status: "failed", summary: message.slice(0, 120) };
  }
  if (event.phase !== "end") return null;
  const text = typeof event.result === "string" ? event.result : "";
  const args = (event.arguments ?? {}) as Record<string, unknown>;
  const summary = typeof args.content === "string" && args.content.trim()
    ? args.content.trim().slice(0, 120)
    : text.slice(0, 120);
  const status = /已记住|已删除|已遗忘/.test(text)
    ? "written"
    : /已经在记忆库里|重复/.test(text)
      ? "unchanged"
      : /未写入|拒绝|失败/.test(text)
        ? "failed"
        : null;
  if (!status || !summary) return null;
  return { layer, action: "write", status, summary };
}

export function buildMemoryReceipts(messages: UIMessage[]): MemoryReceiptItem[] {
  const byCall = new Map<string, MemoryReceiptItem>();
  for (const message of messages) {
    for (const event of message.toolEvents ?? []) {
      const tool = event.name ?? "";
      const callId = event.call_id ?? "";
      if (!callId || !MEMORY_WRITE_TOOLS.has(tool)) continue;
      if (event.phase !== "end" && event.phase !== "error") continue;
      const receipt = structuredReceipt(event) ?? fallbackReceipt(event, tool);
      if (!receipt) continue;
      byCall.set(callId, { ...receipt, callId, tool });
    }
  }
  return [...byCall.values()];
}

export function countWrittenReceipts(items: MemoryReceiptItem[]): number {
  return items.filter((item) => item.status === "written").length;
}
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd webui && bun run test -- src/tests/memory-receipts.test.ts`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add webui/src/lib/types.ts webui/src/lib/memory-receipts.ts webui/src/tests/memory-receipts.test.ts
git commit -m "feat(webui): 记忆回执类型与聚合"
```

---

### Task 7: 回执条组件与挂载

**Files:**
- Create: `webui/src/components/thread/MemoryReceiptBar.tsx`
- Modify: `webui/src/components/thread/ThreadMessages.tsx:379`
- Test: `webui/src/tests/memory-receipt-bar.test.tsx`（新建）

- [ ] **Step 1: 写失败测试**

```tsx
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MemoryReceiptBar } from "@/components/thread/MemoryReceiptBar";
import type { UIMessage } from "@/lib/types";

const message: UIMessage = {
  id: "m1",
  role: "assistant",
  content: "",
  createdAt: 0,
  kind: "trace",
  toolEvents: [
    {
      phase: "end",
      call_id: "c1",
      name: "runtime_memory",
      arguments: { action: "add", target: "user", content: "回复先给结论" },
      receipt: { layer: "runtime", action: "add", status: "written", summary: "回复先给结论" },
    },
    {
      phase: "end",
      call_id: "c2",
      name: "memory_space_remember",
      arguments: { content: "偏好简洁" },
      receipt: { layer: "semantic", action: "add", status: "unchanged", summary: "偏好简洁" },
    },
  ],
};

describe("MemoryReceiptBar", () => {
  it("counts only written receipts and expands details", () => {
    render(<MemoryReceiptBar messages={[message]} />);
    const toggle = screen.getByRole("button");
    expect(toggle).toHaveTextContent("本回合记忆");
    expect(toggle).toHaveTextContent("写入 1");
    expect(toggle).toHaveTextContent("另有 1 条未写入");
    expect(screen.queryByText("回复先给结论")).toBeNull();
    fireEvent.click(toggle);
    expect(screen.getByText("回复先给结论")).toBeInTheDocument();
    expect(screen.getByText("偏好简洁")).toBeInTheDocument();
  });

  it("renders nothing without memory writes", () => {
    render(<MemoryReceiptBar messages={[{ id: "m2", role: "assistant", content: "", createdAt: 0 }]} />);
    expect(screen.queryByTestId("memory-receipt-bar")).toBeNull();
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd webui && bun run test -- src/tests/memory-receipt-bar.test.tsx`
Expected: FAIL，`Failed to resolve import "@/components/thread/MemoryReceiptBar"`

- [ ] **Step 3: 实现组件**

新建 `webui/src/components/thread/MemoryReceiptBar.tsx`：

```tsx
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { ChevronRight } from "lucide-react";

import { buildMemoryReceipts, countWrittenReceipts } from "@/lib/memory-receipts";
import type { UIMessage } from "@/lib/types";
import { cn } from "@/lib/utils";

const LAYER_LABEL: Record<string, [string, string]> = {
  runtime: ["运行时记忆", "Runtime memory"],
  semantic: ["语义记忆", "Semantic memory"],
  document: ["项目文档", "Project document"],
};
const STATUS_LABEL: Record<string, [string, string]> = {
  written: ["已写入", "Saved"],
  unchanged: ["已存在", "Already saved"],
  skipped: ["未写入", "Skipped"],
  failed: ["失败", "Failed"],
};

export function MemoryReceiptBar({ messages }: { messages: UIMessage[] }) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.startsWith("zh");
  const receipts = useMemo(() => buildMemoryReceipts(messages), [messages]);
  const [open, setOpen] = useState(false);
  if (!receipts.length) return null;
  const written = countWrittenReceipts(receipts);
  const others = receipts.length - written;
  return (
    <div data-testid="memory-receipt-bar" className="mt-2 w-full max-w-[45rem]">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-1.5 rounded px-2 py-1 text-left text-xs text-muted-foreground hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ChevronRight aria-hidden className={cn("h-3.5 w-3.5 shrink-0 transition-transform", open && "rotate-90")} />
        <span>{t("message.memoryReceiptTitle", { defaultValue: "本回合记忆" })}</span>
        <span className="tabular-nums">
          {t("message.memoryReceiptWritten", { defaultValue: `写入 ${written}` })}
        </span>
        {others > 0 && (
          <span className="text-[11px] tabular-nums">
            {t("message.memoryReceiptOther", { defaultValue: `另有 ${others} 条未写入` })}
          </span>
        )}
      </button>
      {open && (
        <ul className="mt-1 space-y-1 px-2">
          {receipts.map((item) => (
            <li key={item.callId} className="flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded border border-border/60 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                {LAYER_LABEL[item.layer]?.[zh ? 0 : 1] ?? item.layer}
              </span>
              <span className={cn("text-[10px]", item.status === "failed" ? "text-destructive" : "text-muted-foreground")}>
                {STATUS_LABEL[item.status]?.[zh ? 0 : 1] ?? item.status}
              </span>
              <span className="[overflow-wrap:anywhere]">{item.summary}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
```

- [ ] **Step 4: 挂载到回合活动区块**

在 `webui/src/components/thread/ThreadMessages.tsx` 顶部 import 区加入：

```tsx
import { MemoryReceiptBar } from "@/components/thread/MemoryReceiptBar";
```

把 activity 分支改成：

```tsx
        {unit.type === "activity" ? (
          <>
            <AgentActivityCluster
              messages={unit.messages}
              isTurnStreaming={isTurnStreaming}
              retryStatus={retryStatus}
              hasBodyBelow={hasBodyBelow}
              turnLatencyMs={unit.turnLatencyMs}
              startedAtMs={unit.startedAtMs}
              cliApps={cliApps}
              mcpPresets={mcpPresets}
              onOpenFilePreview={onOpenFilePreview}
            />
            <MemoryReceiptBar messages={unit.messages} />
          </>
        ) : (
```

回执条放在活动集群之外，折叠活动明细时仍可见。

- [ ] **Step 5: 运行测试确认通过**

Run: `cd webui && bun run test -- src/tests/memory-receipt-bar.test.tsx src/tests/thread-messages.test.tsx`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add webui/src/components/thread/MemoryReceiptBar.tsx webui/src/components/thread/ThreadMessages.tsx webui/src/tests/memory-receipt-bar.test.tsx
git commit -m "feat(webui): 回合底部展示本回合记忆回执"
```

---

### Task 8: 写类工具文案归类

**Files:**
- Modify: `webui/src/components/thread/activity/generic-tool-model.ts`
- Test: `webui/src/tests/generic-tool-model.test.ts`

- [ ] **Step 1: 写失败测试**

追加到 `webui/src/tests/generic-tool-model.test.ts` 的 `describe` 内：

```ts
  it.each([
    ['runtime_memory({"action":"add","target":"user","content":"回复先给结论"})', "Wrote memory", "回复先给结论"],
    ['add_memory({"content":"用户偏好简洁","type":"preference"})', "Wrote memory", "用户偏好简洁"],
    ['memory_space_remember({"content":"用户偏好简洁"})', "Wrote memory", "用户偏好简洁"],
    ['memory_delete({"query":"旧偏好"})', "Wrote memory", ""],
  ])("describes memory write %s", (line, label, detail) => {
    const presentation = describeRun(line);
    expect(presentation.label).toBe(label);
    expect(presentation.detail).toBe(detail);
  });

  it("uses Chinese copy for memory writes", async () => {
    await i18n.changeLanguage("zh-CN");
    try {
      const write = parseGenericToolTrace('runtime_memory({"action":"add","target":"user","content":"回复先给结论"})')!;
      expect(describeGenericToolRun([{ trace: write, status: "done" }])).toMatchObject({
        kicker: "记忆写入",
        label: "已写入记忆",
      });
    } finally {
      await i18n.changeLanguage("en");
    }
  });
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd webui && bun run test -- src/tests/generic-tool-model.test.ts`
Expected: FAIL，标签仍是 `Completed runtime_memory`

- [ ] **Step 3: 扩展家族与字段**

在 `webui/src/components/thread/activity/generic-tool-model.ts`：

1. `ToolFamily` 联合类型增加 `"memory-write"`。
2. `ToolField["key"]` 联合类型增加 `"content"` 与 `"old_text"`。
3. 在 `MEMORY_TOOLS` 之后加入：

```ts
const MEMORY_WRITE_TOOLS = new Set([
  "runtime_memory",
  "add_memory",
  "memory_space_remember",
  "memory_delete",
  "memory_space_forget",
]);
```

4. `toolFamily` 里，`if (MEMORY_TOOLS.has(name)) return "memory";` 之前加入：

```ts
  if (MEMORY_WRITE_TOOLS.has(name)) return "memory-write";
```

5. `parseGenericToolTrace` 的 `groupKey` 条件改成：

```ts
    groupKey: family === "generic" || family === "knowledge" || family === "memory-write"
      ? `${family}:${name}`
      : `${family}:${collectedSource ? "collected" : "workspace"}`,
```

6. `safeFields` 的键数组加入 `"content"` 与 `"old_text"`。

- [ ] **Step 4: 补文案与详情**

`activityKicker` 的 `switch (family)` 增加：

```ts
    case "memory-write":
      return chinese ? "记忆写入" : "Memory write";
```

`activityLabel` 开头加入：

```ts
  if (family === "memory-write") {
    return copy(
      ["正在写入记忆", "Writing memory"],
      ["已写入记忆", "Wrote memory"],
      ["写入记忆失败", "Could not write memory"],
    );
  }
```

`activityDetail` 的家族判断链里，`if (family === "memory") return quote(...)` 之前加入：

```ts
  if (family === "memory-write") {
    return safeText(fieldValue(trace, "content") || fieldValue(trace, "old_text"));
  }
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd webui && bun run test -- src/tests/generic-tool-model.test.ts`
Expected: PASS（含既有 recall / knowledge / 排除工具断言）

- [ ] **Step 6: 提交**

```bash
git add webui/src/components/thread/activity/generic-tool-model.ts webui/src/tests/generic-tool-model.test.ts
git commit -m "feat(webui): 记忆写工具归入记忆写入文案"
```

---

### Task 9: 工作台运行时记忆展示（前端）

**Files:**
- Modify: `webui/src/components/workbench/session-workbench-api.ts`
- Modify: `webui/src/components/workbench/workbench-context.tsx`
- Test: `webui/src/tests/workbench-memories.test.tsx`（新建）

- [ ] **Step 1: 写失败测试**

```tsx
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import i18n from "@/i18n";
import { WorkbenchMemories } from "@/components/workbench/workbench-context";
import type { SessionWorkbenchSnapshot } from "@/components/workbench/session-workbench-api";

const snapshot = {
  schema_version: 1,
  session_key: "websocket:a",
  updated_at: null,
  goal: null,
  tasks: [],
  plan: null,
  agents: [],
  memories: [
    {
      id: "m1",
      kind: "long_term",
      title: "偏好简洁",
      content: "偏好简洁",
      source: "session:websocket:a",
      updated_at: null,
      persisted: true,
    },
    {
      id: "r1",
      kind: "working",
      title: "回复先给结论",
      content: "回复先给结论",
      source: "runtime_memory:memory",
      updated_at: null,
      persisted: true,
      workspace_id: "default",
      is_global: true,
      importance: "critical",
      branches: ["main"],
    },
  ],
  skills: [],
  mcp: [],
  limitations: [],
} satisfies SessionWorkbenchSnapshot;

describe("WorkbenchMemories", () => {
  it("labels runtime memory with importance and branch scope", async () => {
    await i18n.changeLanguage("zh-CN");
    try {
      render(<WorkbenchMemories snapshot={snapshot} />);
      expect(screen.getByText("工作记忆")).toBeInTheDocument();
      expect(screen.getByText("长期记忆")).toBeInTheDocument();
      expect(screen.getByText("critical")).toBeInTheDocument();
      expect(screen.getByText(/仅分支.*main/)).toBeInTheDocument();
      expect(screen.getByText(/本项目工作规则/)).toBeInTheDocument();
    } finally {
      await i18n.changeLanguage("en");
    }
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd webui && bun run test -- src/tests/workbench-memories.test.tsx`
Expected: FAIL，`critical` 与分支文案不存在

- [ ] **Step 3: 放宽快照校验**

在 `webui/src/components/workbench/session-workbench-api.ts`：

1. `SessionWorkbenchSnapshot.memories` 元素类型增加 `importance?: string | null;` 与 `branches?: string[];`。
2. `validSnapshot` 里 memories 的行校验追加两项：

```ts
      && (row.importance === undefined || nullableString(row.importance))
      && (row.branches === undefined || (Array.isArray(row.branches) && row.branches.every(string)))
```

- [ ] **Step 4: 渲染运行时记忆信息**

在 `webui/src/components/workbench/workbench-context.tsx` 的 `WorkbenchMemories` 里，徽章行之后加入：

```tsx
        {memory.kind === "working" && memory.importance && <WorkbenchBadge>{memory.importance}</WorkbenchBadge>}
        {memory.kind === "working" && memory.branches?.length ? (
          <span className="text-[10px] text-muted-foreground">
            {text("仅分支", "Branches")} {memory.branches.join(", ")}
          </span>
        ) : null}
```

并把来源那行的三元表达式扩展为：

```tsx
memory.source === "runtime_memory:user" ? text("用户画像", "User profile")
  : memory.source === "runtime_memory:memory" ? text("本项目工作规则", "Project rules")
  : memory.source === "session_scratchpad" ? text("本会话工作记忆", "Session scratchpad")
  : memory.source.startsWith("episode:") ? `${text("会话经历", "Session episode")} ${memory.source.slice(8)}`
  : memory.source.startsWith("session:") ? text("本会话抽取", "Extracted in this session")
  : memory.source
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd webui && bun run test -- src/tests/workbench-memories.test.tsx src/tests/session-workbench.test.tsx`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add webui/src/components/workbench/session-workbench-api.ts webui/src/components/workbench/workbench-context.tsx webui/src/tests/workbench-memories.test.tsx
git commit -m "feat(webui): 工作台展示运行时记忆条目"
```

---

### Task 10: 全量验证与收尾

**Files:**
- 无新增源码；产物写入 `.ai-runtime-artifacts/verifications/`

- [ ] **Step 1: 后端相关测试**

Run: `pytest tests/utils/test_progress_events_receipt.py tests/memory/test_runtime_memory_tool.py tests/agent/test_semantic_memory_tools.py tests/agent/tools/test_project_documents.py tests/webui/test_session_workbench.py tests/agent/test_runner_progress_deltas.py -v`
Expected: PASS

- [ ] **Step 2: 前端测试**

Run: `cd webui && bun run test`
Expected: PASS

- [ ] **Step 3: 前端构建**

Run: `cd webui && bun run build`
Expected: 构建成功，无 TypeScript 报错

- [ ] **Step 4: Lint 与类型检查**

Run: `ruff check nanobot/` 与 `uv run --no-sync basedpyright`
Expected: 无新增错误

- [ ] **Step 5: 手工验收**

对照方案验收 1–8 条逐项核对，重点确认：写入后刷新页面回执仍在、重复保存显示「已存在」、失败显示原因且计数为 0、工作台同时出现长期记忆与运行时记忆。

- [ ] **Step 6: 写验证产物并提交**

把实际命令输出写入 `.ai-runtime-artifacts/verifications/2026-12-04-memory-write-receipt-verification-lite.md`（模板 `harness-kit/artifact-templates/verification-lite.md`），然后：

```bash
git add .ai-runtime-artifacts/verifications/2026-12-04-memory-write-receipt-verification-lite.md
git commit -m "docs(memory): 记录记忆写入回执验证结果"
```

---

## 自检

- **需求覆盖**：方案第 1 节回执模型 → Task 1–4；第 2 节回执条 → Task 6–7；第 3 节工具文案 → Task 8；第 4 节工作台 → Task 5、Task 9；验收 1–8 条 → Task 10。
- **占位符扫描**：无 TBD / TODO / 「类似 Task N」；每个改动步骤都给出完整代码或精确插入位置。
- **类型一致**：`receipt` 字段在后端为 `dict[str, Any]`、前端为 `MemoryReceipt`；`layer` / `status` 取值两边一致；工作台条目统一用 `kind: "working"` 与 `source: runtime_memory:*`。
- **兼容性**：`receipt` 仅在有值时写入负载，既有严格相等断言不受影响；工作台用 `getattr` 取新操作，旧测试替身与旧接线继续可用。

## Next

- 计划确认 → 说「开始实现」或「执行」（走 `orchestration`，按 `*-dispatch.md` 派发）
- 需要调整 → 直接说修改意见
- 想改并行策略 → 改 `*-dispatch.md` 并告知
