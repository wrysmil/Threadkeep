"""WebUI 记忆复核 API 真人流程验证。

造 3 条真实记忆 → 把一条拨到过期（review_due） → 走 memory-review 复核 →
确认 review_after 被排到下一个周期、review_due 变 False；并验证 restore 与 404。
"""
from __future__ import annotations

import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone

from threadkeep.webui.memory_services import MemoryServices
from threadkeep.webui.memory_api import (
    create_memory,
    list_memories_payload,
    mark_memory_reviewed,
    restore_memory,
    WebUIMemoryError,
)


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="mem-api-demo-")
    services = MemoryServices.for_workspace("default", __import__("pathlib").Path(tmp))

    ids = []
    for content in (
        "偏好用 uv 管理 Python 环境",
        "合并前必须跑 ruff 和 basedpyright",
        "回答尽量给结论优先",
    ):
        row = create_memory(services, content=content, type="preference", importance_score=0.8)
        ids.append(row["memory"]["id"])

    # 第一条拨到过期：review_after 设为过去
    past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with services.database.connect() as conn:
        conn.execute("UPDATE memories SET review_after=? WHERE id=?", (past, ids[0]))

    listing = list_memories_payload(services)
    due_before = {m["id"]: m["review_due"] for m in listing["items"]}
    print("复核前 review_due:", due_before)
    assert due_before[ids[0]] is True, "过期条应 review_due=True"
    assert sum(due_before.values()) == 1

    # 走复核
    result = mark_memory_reviewed(services, ids[0])
    m = result["memory"]
    print(f"\n复核后：id={m['id']} review_after={m['review_after']} "
          f"last_reviewed_at={m['last_reviewed_at']}")
    assert m["review_due"] is False, "复核后应不再 review_due"
    assert m["last_reviewed_at"], "应写入 last_reviewed_at"

    # 复核不存在的 id → 404
    try:
        mark_memory_reviewed(services, "does-not-exist")
        raise SystemExit("预期 404 未触发")
    except WebUIMemoryError as e:
        print(f"\n不存在 id 复核 → status={e.status} {e}")
        assert e.status == 404

    # restore 已归档：模拟真归档（expires_at 拨到过去），restore 应清空 expires_at 并重排周期
    with services.database.connect() as conn:
        conn.execute(
            "UPDATE memories SET expires_at=?, review_after=? WHERE id=?",
            (past, past, ids[1]),
        )
    r2 = restore_memory(services, ids[1])
    print(f"\nrestore 后 expires_at={r2['memory']['expires_at']} review_after={r2['memory']['review_after']} review_due={r2['memory']['review_due']}")
    assert r2["memory"]["expires_at"] is None, "restore 应清空 expires_at"
    assert r2["memory"]["review_due"] is False, "restore 后应重排周期"

    print("\n✅ WebUI 记忆复核 API 验证通过（到期判定 / 复核重排 / 404 / 恢复）")


if __name__ == "__main__":
    main()
