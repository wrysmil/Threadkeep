"""Bounded, read-only projection of real session workbench state."""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from collections.abc import Mapping
from html import unescape
from typing import Any, cast

from loguru import logger

from threadkeep.agent.tools.mcp import _tool_prefix  # pyright: ignore[reportPrivateUsage]
from threadkeep.agent.tools.update_plan import MAX_PLAN_STEPS, PLAN_KEY, PLAN_STATUSES
from threadkeep.memory.provenance import memory_visibility_ids, session_memory_workspace_id
from threadkeep.session.goal_state import goal_state_raw, parse_goal_state
from threadkeep.session.manager import Session
from threadkeep.webui.memory_routes import MemorySettingsOperations
from threadkeep.webui.session_identity import webui_chat_id
from threadkeep.webui.subagent_execution_routes import SubagentExecutionSettingsOperations

_MAX_CONTENT = 4000
_MAX_HISTORY = 500
_MAX_CAPABILITIES = 100
_MAX_KNOWLEDGE_QUERIES = 5
_MAX_KNOWLEDGE_SOURCES = 8
_KNOWLEDGE_TOOLS = frozenset({"knowledge_search", "knowledge_read"})
_RESULT_TAG_RE = re.compile(r"<result\b([^>]*)>")
_ATTR_RE = re.compile(r'([a-zA-Z_][\w-]*)="([^"]*)"')


def _text(value: Any, limit: int = _MAX_CONTENT) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _rows(value: Any, limit: int) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [cast(dict[str, Any], row) for row in cast(list[Any], value)[:limit]
            if isinstance(row, dict)]


def _mapping(value: Any) -> dict[str, Any] | None:
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


def _task(row: dict[str, Any]) -> dict[str, str] | None:
    title = _text(row.get("title"), 300)
    step_id = _text(row.get("id"), 64)
    status = row.get("status")
    if not title or not step_id or status not in PLAN_STATUSES:
        return None
    return {"id": step_id, "title": title, "status": status, "source": "plan"}


def _session_project_path(session: Session) -> str | None:
    metadata = getattr(session, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    scope = cast(dict[str, Any], metadata).get("workspace_scope")
    if not isinstance(scope, dict):
        return None
    project_path = cast(dict[str, Any], scope).get("project_path")
    return project_path if isinstance(project_path, str) and project_path.strip() else None


_GIT_BRANCH_TTL_SECONDS = 30.0
_git_branch_cache: dict[str, tuple[float, str | None]] = {}


def _git_branch(path: str | None) -> str | None:
    if not path:
        return None
    now = time.monotonic()
    cached = _git_branch_cache.get(path)
    if cached is not None and now - cached[0] < _GIT_BRANCH_TTL_SECONDS:
        return cached[1]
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
        _git_branch_cache[path] = (now, None)
        return None
    name = result.stdout.strip()
    if result.returncode != 0 or not name or name == "HEAD":
        _git_branch_cache[path] = (now, None)
        return None
    _git_branch_cache[path] = (now, name)
    return name


def _observed_tools(session: Session) -> tuple[Counter[str], set[str]]:
    """Count calls; successful Skill file reads are evidence of actual usage."""
    calls: Counter[str] = Counter()
    read_requests: dict[str, str] = {}
    used_skills: set[str] = set()
    for message in session.messages[-_MAX_HISTORY:]:
        for call in _rows(message.get("tool_calls"), 50):
            function = _mapping(call.get("function"))
            if function is None:
                continue
            name = _text(function.get("name"), 150)
            if name.startswith("mcp_"):
                calls[name] += 1
            if name != "read_file":
                continue
            arguments = function.get("arguments")
            if isinstance(arguments, str) and len(arguments) <= 4096:
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    continue
            arguments = _mapping(arguments)
            if arguments is None:
                continue
            path = _text(arguments.get("path"), 2000).replace("\\", "/").rstrip("/")
            if path.endswith("/SKILL.md"):
                read_requests[_text(call.get("id"), 150)] = path.split("/")[-2]
        if message.get("role") == "tool":
            call_id = _text(message.get("tool_call_id"), 150)
            content = message.get("content")
            if (call_id and call_id in read_requests and not message.get("is_error")
                    and isinstance(content, str) and content.strip()
                    and not content.lstrip().startswith(("Error:", "error:"))):
                used_skills.add(read_requests[call_id])
    return calls, used_skills


def _knowledge_activity(session: Session) -> dict[str, Any]:
    """Project knowledge tool calls and search citations from recent messages.

    Search output is an XML-ish block. Only the ``<result>`` attributes are
    parsed, so truncated bodies or new notice kinds cannot break the workbench.
    """
    searches = 0
    reads = 0
    empty = 0
    failed = 0
    queries: list[str] = []
    collected: list[dict[str, str | None]] = []
    seen_chunks: set[str] = set()
    pending: dict[str, str] = {}

    for message in session.messages[-_MAX_HISTORY:]:
        for call in _rows(message.get("tool_calls"), 50):
            function = _mapping(call.get("function"))
            if function is None:
                continue
            name = _text(function.get("name"), 150)
            if name not in _KNOWLEDGE_TOOLS:
                continue
            arguments = function.get("arguments")
            if isinstance(arguments, str) and len(arguments) <= 4096:
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = {}
            arguments = _mapping(arguments) or {}
            if name == "knowledge_search":
                searches += 1
                query = _text(arguments.get("query"), 300)
                if query:
                    queries.append(query)
            else:
                reads += 1
            call_id = _text(call.get("id"), 150)
            if call_id:
                pending[call_id] = name
        if message.get("role") != "tool":
            continue
        call_id = _text(message.get("tool_call_id"), 150)
        name = pending.pop(call_id, None) if call_id else None
        if name is None:
            continue
        content = message.get("content")
        if message.get("is_error") or not isinstance(content, str):
            failed += 1
            continue
        if name != "knowledge_search":
            continue
        blocks = _RESULT_TAG_RE.findall(content)
        if not blocks:
            if "检索失败" in content or content.lstrip().startswith(("Error:", "error:")):
                failed += 1
            else:
                empty += 1
            continue
        for block in blocks:
            attrs = {key: unescape(value) for key, value in _ATTR_RE.findall(block)}
            chunk_id = attrs.get("chunk", "")
            if not chunk_id or chunk_id in seen_chunks:
                continue
            seen_chunks.add(chunk_id)
            collected.append({
                "doc_id": attrs.get("doc", ""),
                "chunk_id": chunk_id,
                "title": attrs.get("title", ""),
                "kb": attrs.get("kb", ""),
                "heading": attrs.get("heading", ""),
                "page": attrs.get("page") or None,
                "score": attrs.get("score", ""),
            })
    return {
        "calls": searches,
        "reads": reads,
        "empty": empty,
        "failed": failed,
        "queries": list(dict.fromkeys(queries))[-_MAX_KNOWLEDGE_QUERIES:],
        "sources": collected[-_MAX_KNOWLEDGE_SOURCES:],
    }


def session_workbench_payload(
    session: Session, *,
    memory_operations: MemorySettingsOperations | None = None,
    execution_operations: SubagentExecutionSettingsOperations | None = None,
    skills: list[dict[str, Any]] | None = None,
    always_skills: list[str] | None = None,
    mcp_status: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Use gateway-owned services; never create stores or invoke models here."""
    limitations: list[str] = []

    def unavailable(module: str) -> None:
        limitations.append(f"{module}_unavailable")
        logger.bind(event="workbench_source_unavailable", source=module,
                    session_key=session.key).warning("Workbench source is unavailable")

    raw_plan = _mapping(session.metadata.get(PLAN_KEY))
    plan = None
    tasks: list[dict[str, str]] = []
    if raw_plan is not None:
        tasks = [task for row in _rows(raw_plan.get("steps"), MAX_PLAN_STEPS)
                 if (task := _task(row)) is not None]
        plan = {"explanation": _text(raw_plan.get("explanation"), 1000),
                "steps": tasks, "updated_at": _text(raw_plan.get("updated_at"), 80) or None}
    raw_goal = parse_goal_state(goal_state_raw(session.metadata))
    goal = None
    if isinstance(raw_goal, dict) and _text(raw_goal.get("objective")):
        goal = {"objective": _text(raw_goal.get("objective")),
                "status": _text(raw_goal.get("status"), 40)}
        for key in ("ui_summary", "recap"):
            value = _text(raw_goal.get(key), 1000)
            if value:
                goal[key] = value
        if plan is None:
            status = {"active": "in_progress", "blocked": "blocked", "completed": "completed",
                      "cancelled": "cancelled"}.get(goal["status"], "pending")
            tasks = [{"id": "sustained-goal", "title": goal["objective"][:300],
                      "status": status, "source": "goal"}]

    agents: list[dict[str, str]] = []
    if execution_operations is None:
        limitations.append("subagent_executions_unavailable")
    else:
        try:
            page = execution_operations.list_executions(chat_id=webui_chat_id(session.key) or "", limit=20)
            for row in _rows(page.get("executions"), 20):
                invocation_id = _text(row.get("invocationId"), 80)
                if invocation_id:
                    agents.append({"id": invocation_id, "invocation_id": invocation_id,
                                   "name": _text(row.get("agentName"), 100),
                                   "status": _text(row.get("status"), 40),
                                   "detail": _text(row.get("lastAction") or row.get("title"), 300)})
        except Exception:
            unavailable("subagent_executions")

    memories: list[dict[str, Any]] = []
    seen: set[str] = set()
    resolver = memory_operations.list_memories_by_session if memory_operations else None
    if resolver is None:
        limitations.append("memory_unavailable")
    else:
        try:
            workspace_id = session_memory_workspace_id(session)
            rows = resolver(
                session_id=session.key, limit=20,
                workspace_ids=memory_visibility_ids(workspace_id),
            ).get("items", [])
            for row in _rows(rows, 20):
                content = _text(row.get("content"))
                memory_id = _text(row.get("id"), 100)
                if not content or not memory_id or memory_id in seen:
                    continue
                seen.add(memory_id)
                row_workspace = _text(row.get("workspace_id"), 64) or "default"
                memories.append({
                    "id": memory_id,
                    "kind": "long_term",
                    "title": content[:80],
                    "content": content,
                    "source": "session:" + session.key,
                    "updated_at": _text(row.get("updated_at"), 80) or None,
                    "persisted": True,
                    "workspace_id": row_workspace,
                    "is_global": row_workspace == "default",
                })
        except Exception:
            unavailable("session_memories")

    runtime_reader = getattr(memory_operations, "runtime_memory_for_session", None)
    runtime_memory_truncated = 0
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
                runtime_shown = 0
                for row in _rows(projection.get(key), 20):
                    content = _text(row.get("content"))
                    memory_id = _text(row.get("id"), 100)
                    if not content or not memory_id or memory_id in seen:
                        continue
                    seen.add(memory_id)
                    runtime_shown += 1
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
                        "branches": [
                            str(item) for item in cast(list[Any], row.get("branches") or [])
                        ][:8],
                    })
                runtime_counts = projection.get("counts")
                total: Any = (
                    cast(dict[str, Any], runtime_counts).get(key)
                    if isinstance(runtime_counts, dict)
                    else None
                )
                if isinstance(total, int):
                    runtime_memory_truncated += max(0, total - runtime_shown)
        except Exception:
            unavailable("runtime_memory")

    calls, used_skills = _observed_tools(session)
    projected_skills: list[dict[str, str]] = []
    always = set(always_skills or [])
    for row in _rows(skills or [], _MAX_CAPABILITIES):
        name = _text(row.get("name"), 100)
        if not name or not row.get("enabled") or not row.get("available"):
            continue
        status = "used" if name in used_skills else "always_loaded" if name in always else "available"
        projected_skills.append({"name": name, "status": status, "source": _text(row.get("source"), 40)})
    if skills is None:
        limitations.append("skills_unavailable")
    limitations.append("skill_usage_tracks_successful_file_reads_only")
    if len(session.messages) > _MAX_HISTORY:
        limitations.append("tool_usage_limited_to_recent_500_messages")

    statuses = dict(list((mcp_status or {}).items())[:_MAX_CAPABILITIES])
    counts: Counter[str] = Counter()
    names_by_length = sorted(statuses, key=len, reverse=True)
    for name, count in calls.items():
        server = next((key for key in names_by_length if name.startswith(_tool_prefix(key))), name)
        counts[server] += count
    mcp = [{"name": _text(name, 150),
            "status": statuses.get(name, "observed") if statuses.get(name, "observed") in
                {"connecting", "connected", "failed", "observed", "configured"} else "unknown",
            "calls": counts[name], "successes": None, "failures": None}
           for name in sorted(set(statuses) | set(counts))[:_MAX_CAPABILITIES]]
    if mcp_status is None:
        limitations.append("mcp_connection_state_unavailable")
    if calls:
        limitations.append("mcp_call_outcomes_not_tracked")
    return {"schema_version": 1, "session_key": session.key,
            "updated_at": session.updated_at.isoformat() if session.updated_at else None,
            "goal": goal, "tasks": tasks, "plan": plan, "agents": agents,
            "memories": memories, "skills": projected_skills, "mcp": mcp,
            "knowledge": _knowledge_activity(session),
            "runtime_memory_truncated": runtime_memory_truncated,
            "limitations": list(dict.fromkeys(limitations))}
