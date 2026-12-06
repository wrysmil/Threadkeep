"""主动盘账 + 变更留痕 + 删除审计 端到端实跑（真库，仅不启 gateway）。
演示：造重复/到期/长期未用记忆 → 预演 → 真盘账 → 查 change_log → 手动删除写流水。
"""
import json, tempfile, pathlib
from datetime import datetime, timedelta, timezone
from threadkeep.memory.models import Memory, MemoryType, MemoryPriority
from threadkeep.memory.repository import add_memory, get_memory
from threadkeep.memory.decay import run_consolidation
from threadkeep.webui.memory_services import MemoryServices
from threadkeep.webui.memory_api import list_memory_changes, delete_memory

now = datetime.now(timezone.utc)
def _iso(d): return (now - timedelta(days=d)).isoformat()

def mem(content, imp=0.3, created=10, last=None):
    return Memory(id=__import__("uuid").uuid4().hex, content=content,
        created_at=_iso(created), updated_at=_iso(created), type=MemoryType.FACT,
        priority=MemoryPriority.LONG_TERM, source="manual", importance_score=imp,
        last_accessed_at=_iso(last) if last is not None else None,
        scope="global", workspace_id="demo-ws")

svc = MemoryServices.for_workspace("demo-ws", pathlib.Path(tempfile.mkdtemp()))
with svc.database.connect() as c:
    for m in [mem("同一事实的重复表述", 0.5), mem("同一事实的重复表述", 0.9),
              mem("长期未用且到期", 0.2, created=400)]:
        add_memory(c, m)
    c.execute("UPDATE memories SET review_after=? WHERE content='长期未用且到期'", (_iso(2),))

print("=== 预演（dry-run，不落库）===")
pre = run_consolidation(svc.database, workspace_id="demo-ws", dry_run=True, trigger="manual_cmd")
print(pre.summary())
print("预演后 change_log 条数:", list_memory_changes(svc)["total"], "(应为 0)")

print("\n=== 真盘账 ===")
rep = run_consolidation(svc.database, workspace_id="demo-ws", trigger="manual_cmd")
print(rep.summary())
print("report.changes:", json.dumps(rep.changes, ensure_ascii=False))

print("\n=== 变更流水（memory_change_log）===")
for it in list_memory_changes(svc)["items"]:
    print(f"  [{it['action']}] {it['summary'][:20]} source={it['source']}")

print("\n=== 手动删除 → 删除流水 ===")
# 新建一条干净记忆再删，避免外键引用
from threadkeep.webui.memory_api import create_memory
victim = create_memory(svc, content="即将被删除的临时记忆", type="fact")["memory"]["id"]
delete_memory(svc, victim)
deletes = list_memory_changes(svc, action="delete")
print(f"删除流水条数: {deletes['total']}, 最近一条 source={deletes['items'][0]['source'] if deletes['items'] else 'N/A'}")

assert pre.stats.merged == 1 and pre.stats.archived == 1
assert list_memory_changes(svc, action="delete")["total"] == 1
print("\n✅ 主动盘账 + 变更留痕 + 删除审计 端到端通过")
