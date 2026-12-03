"""Exercise over-capacity inputs against the live gateway and real document tools."""

import asyncio
import json
import sys
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

from websockets.asyncio.client import connect

from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.project_documents import (
    PROJECT_DOCUMENT_STATE, DocumentCreateTool, DocumentManageTool, DocumentSearchTool,
    ProjectDocumentTurnState,
)
from nanobot.config.loader import set_config_path
from nanobot.memory.project_document_scopes import registered_project_scopes, strict_workspace_id
from nanobot.memory.project_documents import ProjectDocumentService

ROOT = Path("D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/memory-live")
BASE = "http://127.0.0.1:18765"
set_config_path(ROOT / "config.json")


async def profile(body):
    request = Request(BASE + "/webui/bootstrap",
                      headers={"Authorization": "Bearer synthetic-memory-live-test"})
    with urlopen(request, timeout=20) as response:
        auth = json.load(response)["token"]
    request_id = str(uuid4())
    async with connect(f"ws://127.0.0.1:18765/ws?client_id=memory-qa&token={auth}") as ws:
        await ws.send(json.dumps({
            "type": "webui_request", "request_id": request_id, "action": "memory.runtime_upsert",
            "payload": {"act": "add", "target": "user", "content": body},
        }))
        async with asyncio.timeout(20):
            while True:
                result = json.loads(await ws.recv())
                if result.get("request_id") == request_id:
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                    return


async def documents():
    service = ProjectDocumentService(ROOT / "workspace", registered_project_scopes)
    search = DocumentSearchTool(lambda: service, lambda: True)
    ordinary = DocumentCreateTool(lambda: service, lambda: True)
    manage = DocumentManageTool(lambda: service, lambda: True)
    for label in ("count", "bytes"):
        scope = strict_workspace_id(ROOT / label)
        assert scope
        before = service.list(workspace_id=scope)["usage"]
        state = ProjectDocumentTurnState(scope)
        with request_context(RequestContext(channel="websocket", chat_id="capacity-qa",
                                            attributes={PROJECT_DOCUMENT_STATE: state})):
            assert not (await search.execute(query=f"rejected-{label}")).is_error
            result = await ordinary.execute(title="QA rejected", content=f"rejected-{label}")
        assert result.is_error and "ACTIVE_CAPACITY_EXCEEDED" in result, result
        assert service.list(workspace_id=scope)["usage"] == before
        print(label, "ordinary create refused", result, before, flush=True)
    scope = strict_workspace_id(ROOT / "bytes")
    assert scope
    state = ProjectDocumentTurnState(scope)
    with request_context(RequestContext(channel="websocket", chat_id="capacity-qa",
                                        attributes={PROJECT_DOCUMENT_STATE: state})):
        assert not (await search.execute(query="byte-capacity-new")).is_error
        oversized = await ordinary.execute(title="Oversized", content="z" * (256 * 1024 + 1))
        assert oversized.is_error and "DOCUMENT_TOO_LARGE" in oversized, oversized
        print("single document >256 KiB refused", oversized, flush=True)
        receipt = await manage.execute(action="create", title="Byte capacity QA",
                                       content="byte-capacity-new")
    assert not receipt.is_error, receipt
    actual = json.loads(receipt)
    hits = service.search(workspace_id=scope, query="bytes-marker-001", include_archived=True)
    archived = [(row["id"], row["status"]) for row in hits["items"]]
    assert archived == [(actual["maintenance"]["archivedDocumentIds"][0], "archived")], archived
    assert actual["usage"]["activeBytes"] <= 10 * 1024 * 1024
    print("byte-limit manage + archived original searchable", actual["usage"], archived, flush=True)


if __name__ == "__main__":
    asyncio.run(profile(sys.argv[1]) if len(sys.argv) == 2 else documents())
