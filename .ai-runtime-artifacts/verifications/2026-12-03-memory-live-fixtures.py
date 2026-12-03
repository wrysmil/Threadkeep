"""Prepare and inspect only the isolated browser-test data."""

import json
import subprocess
import sys
from uuid import NAMESPACE_URL, uuid5
from pathlib import Path

from nanobot.config.loader import set_config_path
from nanobot.memory.database import MemoryDatabase
from nanobot.memory.project_document_scopes import registered_project_scopes, strict_workspace_id
from nanobot.memory.project_documents import ProjectDocumentService
from nanobot.memory.runtime import apply_runtime_mutation
from nanobot.webui.sidebar_state import write_webui_sidebar_state

ROOT = Path("D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/memory-live")
set_config_path(ROOT / "config.json")
WORKSPACE = ROOT / "workspace"
PROJECTS = {"alpha": "记忆实测甲", "beta": "记忆实测乙", "count": "文档份数实测", "bytes": "文档字节实测"}


def projects():
    entries = []
    for name, title in PROJECTS.items():
        path = ROOT / name
        path.mkdir(exist_ok=True)
        if not (path / ".git").exists():
            subprocess.run(["git", "init", "-q", "-b", "live-qa", str(path)], check=True)
            subprocess.run(["git", "-C", str(path), "-c", "user.name=Memory Test",
                            "-c", "user.email=qa@example.invalid", "commit", "--allow-empty",
                            "-qm", "Synthetic workspace"], check=True)
        entries.append({"path": str(path), "name": title})
    write_webui_sidebar_state({"project_entries": entries})
    print(registered_project_scopes())


def runtime(name):
    database = MemoryDatabase(WORKSPACE)
    with database.connect() as conn:
        if name == "profile":
            current = conn.execute(
                "SELECT SUM(length(CAST(content AS BLOB))), COUNT(*) FROM runtime_memory WHERE target='user'"
            ).fetchone()
            used = int(current[0] or 0) + max(int(current[1]) - 1, 0) * 2
            content = "qa-profile-" + "p" * (4088 - used - (2 if current[1] else 0) - 11)
            apply_runtime_mutation(conn, {"action": "add", "content": content},
                                   target="user", workspace_id="default")
        elif name == "duplicate":
            conn.execute("DELETE FROM runtime_memory WHERE id='qa-duplicate'")
            conn.execute("DELETE FROM runtime_memory WHERE target='user' AND content LIKE 'qa-profile-%'")
            apply_runtime_mutation(conn, {"action": "add", "content": "qa-profile-repeat-" + "d" * 1900},
                                   target="user", workspace_id="default")
            conn.execute("""INSERT INTO runtime_memory
                SELECT 'qa-duplicate', target, content || ' ', 'low', workspace_id, branches,
                       created_at, updated_at FROM runtime_memory WHERE content LIKE 'qa-profile-repeat-%'""")
        elif name == "working":
            scope = strict_workspace_id(ROOT / "beta")
            assert scope
            for label, length, importance, branches in (
                ("qa-low-rule", 3900, "low", None),
                ("qa-critical-rule", 3100, "critical", None),
                ("qa-branch-rule", 3050, "normal", ["live-qa"]),
            ):
                content = label + " " + "w" * (length - len(label) - 1)
                apply_runtime_mutation(
                    conn, {"action": "add", "content": content, "importance": importance},
                    target="memory", workspace_id=scope, branches=branches,
                )
        rows = conn.execute("SELECT target, workspace_id, importance, branches, length(CAST(content AS BLOB)) AS bytes, substr(content,1,220) AS sample FROM runtime_memory ORDER BY created_at")
        print(json.dumps([dict(row) for row in rows], ensure_ascii=True))
        archives = conn.execute("SELECT workspace_id, substr(content,1,40) AS sample, source FROM memories WHERE source='runtime_archive'")
        print(json.dumps([dict(row) for row in archives], ensure_ascii=True))


def documents():
    service = ProjectDocumentService(WORKSPACE, registered_project_scopes)
    for label, count, size in (("count", 500, 64), ("bytes", 40, 256 * 1024)):
        scope = strict_workspace_id(ROOT / label)
        assert scope
        ids = []
        for index in range(count):
            prefix = f"{label}-marker-{index:03d}\n"
            request_id = str(uuid5(NAMESPACE_URL, f"zhixu-live-seed-{label}-{index}"))
            result = service.create(workspace_id=scope, request_id=request_id,
                                    title=f"{label}-title-{index:03d}",
                                    content=prefix + "x" * (size - len(prefix)))
            ids.append(result["document"]["id"])
        # Access the oldest document so the next-oldest should be the LRU.
        service.detail(workspace_id=scope, id=ids[0])
        print(label, service.list(workspace_id=scope)["usage"], "expected LRU", ids[1])


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "projects":
        projects()
    elif action == "documents":
        documents()
    else:
        runtime(action)
