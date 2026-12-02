---
artifact: implementation-plan
route: superpowers:writing-plans
skills:
  - writing-plans
skills_evidence:
  - ~/.agents/skills/writing-plans/SKILL.md
source:
  - .ai-runtime-artifacts/specs/2026-12-02-runtime-memory-spec.md
  - .ai-runtime-artifacts/stack/2026-12-02-agent-memory-stack.md
  - AGENTS.md
  - harness-kit/core/routing.md
dispatch: .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-dispatch.md
created_at: 2026-12-02
status: draft
approved: false
---

# 第一阶段：运行时记忆 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: 按任务顺序执行；每个任务先写失败测试再写实现。步骤用 `- [ ]` 勾选跟踪。

**Goal:** 让知序拥有可跨会话生效的运行时记忆：结构化存储用户画像与工作规则，Agent 可通过 `runtime_memory` 工具增改删，记忆中心可管理，新回合自动加载。

**Architecture:** 复用现有 SQLite 记忆库（`<workspace>/memory/state.db`）新增 `runtime_memory` 表；仓储层提供 CRUD，服务层负责正文规范化、精确去重、唯一匹配、容量与快照；Agent 工具与 WebUI 都调用同一服务；回合构建时把快照拼进现有工作记忆注入槽，不改转录构建器签名。

**Tech Stack:** Python 3.11+ / SQLite / pytest / React 18 + TypeScript + Vite + Vitest。

**TDD Required:** YES

---

## 交付边界

本计划只做第一阶段。项目文档、语义记忆替换、旧工作记忆与情节记忆下线、空闲审查与容量归档都留到后续阶段，本阶段不得删除 `memories`、`episodes`、`scratchpad` 任何表或代码。

本轮拆成 7 个串行任务，无并行 WU，故 `dispatch: .ai-runtime-artifacts/plans/2026-12-02-runtime-memory-dispatch.md`，由 Leader 在本会话按顺序直做。

## 文件结构

| 文件 | 职责 |
| --- | --- |
| `nanobot/memory/models.py`（改） | 新增 `RuntimeMemoryTarget`、`RuntimeMemoryImportance`、`RuntimeMemoryEntry` |
| `nanobot/memory/database.py`（改） | `_SCHEMA_STATEMENTS` 增加建表与索引；`_SCHEMA_VERSION` 升到 `"4"` |
| `nanobot/memory/repository.py`（改） | 增加 `runtime_memory` 的 CRUD 函数 |
| `nanobot/memory/runtime.py`（新） | 规范化、去重、匹配、容量、快照的纯领域服务 |
| `nanobot/agent/tools/runtime_memory.py`（新） | Agent 工具 `runtime_memory` |
| `nanobot/agent/loop.py`（改） | 注入工具依赖、按回合拼接运行时记忆段 |
| `nanobot/webui/memory_api.py`（改） | 管理页读取/写入 payload |
| `nanobot/webui/memory_routes.py`（改） | 新增三个管理动作的派发 |
| `nanobot/webui/gateway_services.py`、`settings_routes.py`（改） | 装配新 action |
| `webui/src/lib/api.ts`（改） | 前端请求封装 |
| `webui/src/components/settings/memory/RuntimeMemoryView.tsx`（新） | 管理界面 |
| `webui/src/components/settings/memory/MemorySection.tsx`（改） | 增加「运行时记忆」页签 |
| `tests/memory/test_runtime_memory*.py`（新） | 后端测试 |
| `webui/src/tests/runtime-memory-view.test.tsx`（新） | 前端测试 |

---

### Task 1: 数据模型与表结构

**Files:**
- Modify: `nanobot/memory/models.py`（追加三个类型，放在 `ScratchpadEntry` 之后）
- Modify: `nanobot/memory/database.py`（`_SCHEMA_VERSION`、`_SCHEMA_STATEMENTS`）
- Test: `tests/memory/test_runtime_memory_schema.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
"""runtime_memory 表结构与迁移。"""

from pathlib import Path

import pytest

from nanobot.memory.database import MemoryDatabase


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    return tmp_path


def test_runtime_memory_table_exists(workspace: Path):
    db = MemoryDatabase(workspace)
    db.init_schema()
    with db.connect() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(runtime_memory)")}
    assert columns == {
        "id", "target", "content", "importance",
        "workspace_id", "branches", "created_at", "updated_at",
    }


def test_duplicate_content_in_same_scope_is_rejected(workspace: Path):
    db = MemoryDatabase(workspace)
    db.init_schema()
    row = ("a", "user", "回复先给结论", "normal", "default", "[]", "t0", "t0")
    duplicate = ("b", "user", "回复先给结论", "low", "default", "[]", "t1", "t1")
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO runtime_memory VALUES (?,?,?,?,?,?,?,?)", row
        )
        with pytest.raises(Exception):
            conn.execute(
                "INSERT INTO runtime_memory VALUES (?,?,?,?,?,?,?,?)", duplicate
            )


def test_init_schema_is_idempotent_and_keeps_existing_rows(workspace: Path):
    """升级不能动已有记忆行：重跑建表只加新表。"""
    db = MemoryDatabase(workspace)
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO memories (id, content, created_at, updated_at) "
            "VALUES ('m1', '旧记忆', 't0', 't0')"
        )
    db.init_schema()
    with db.connect() as conn:
        kept = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    assert kept == 1


def test_schema_version_is_bumped(workspace: Path):
    db = MemoryDatabase(workspace)
    db.init_schema()
    with db.connect() as conn:
        version = conn.execute(
            "SELECT value FROM _schema_meta WHERE key = 'version'"
        ).fetchone()[0]
    assert version == "4"
```

- [ ] **Step 2: 运行测试确认失败**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_schema.py -v
```

期望：`sqlite3.OperationalError: no such table: runtime_memory`，以及版本断言失败。

- [ ] **Step 3: 写最小实现**

`nanobot/memory/models.py` 追加：

```python
class RuntimeMemoryTarget(str, Enum):
    USER = 'user'
    MEMORY = 'memory'


class RuntimeMemoryImportance(str, Enum):
    CRITICAL = 'critical'
    NORMAL = 'normal'
    LOW = 'low'


@dataclass
class RuntimeMemoryEntry:
    id: str
    target: RuntimeMemoryTarget
    content: str
    workspace_id: str = 'default'
    importance: RuntimeMemoryImportance = RuntimeMemoryImportance.NORMAL
    branches: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=_default_now)
    updated_at: str = field(default_factory=_default_now)

    def to_row(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'target': self.target.value,
            'content': self.content,
            'importance': self.importance.value,
            'workspace_id': self.workspace_id,
            'branches': json.dumps(self.branches, ensure_ascii=False),
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }
```

`nanobot/memory/database.py`：`_SCHEMA_VERSION` 改为 `"4"`，在 `_SCHEMA_STATEMENTS` 末尾追加：

```python
    """CREATE TABLE IF NOT EXISTS runtime_memory (
        id TEXT PRIMARY KEY,
        target TEXT NOT NULL CHECK (target IN ('user', 'memory')),
        content TEXT NOT NULL,
        importance TEXT NOT NULL DEFAULT 'normal'
            CHECK (importance IN ('critical', 'normal', 'low')),
        workspace_id TEXT NOT NULL DEFAULT 'default',
        branches TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_runtime_memory_unique
        ON runtime_memory(target, workspace_id, content, branches)""",
    """CREATE INDEX IF NOT EXISTS idx_runtime_memory_scope
        ON runtime_memory(target, workspace_id)""",
```

- [ ] **Step 4: 运行测试确认通过**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_schema.py tests/memory/test_database.py -v
```

期望：全部 PASS，`test_database.py` 无回归。

- [ ] **Step 5: 提交**

```bash
git add nanobot/memory/models.py nanobot/memory/database.py tests/memory/test_runtime_memory_schema.py
git commit -m "feat(memory): 新增运行时记忆表与数据模型"
```

---

### Task 2: 仓储层读写

**Files:**
- Modify: `nanobot/memory/repository.py`
- Test: `tests/memory/test_runtime_memory_repository.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
from pathlib import Path

import pytest

from nanobot.memory.database import MemoryDatabase
from nanobot.memory.models import RuntimeMemoryEntry, RuntimeMemoryTarget
from nanobot.memory.repository import (
    add_runtime_memory,
    delete_runtime_memory,
    list_runtime_memory,
    update_runtime_memory,
)


@pytest.fixture
def db(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def _entry(memory_id: str, content: str, workspace_id: str = "default") -> RuntimeMemoryEntry:
    return RuntimeMemoryEntry(
        id=memory_id,
        target=RuntimeMemoryTarget.MEMORY,
        content=content,
        workspace_id=workspace_id,
    )


def test_add_then_list_filters_by_target_and_scope(db: MemoryDatabase):
    with db.connect() as conn:
        add_runtime_memory(conn, _entry("1", "文档一律中文", "default"))
        add_runtime_memory(conn, _entry("2", "项目甲规则", "ws-a"))
        rows = list_runtime_memory(conn, target="memory", workspace_ids=("default", "ws-a"))
        other = list_runtime_memory(conn, target="memory", workspace_ids=("ws-b",))
    assert [row.id for row in rows] == ["1", "2"]
    assert other == []


def test_update_writes_all_fields(db: MemoryDatabase):
    with db.connect() as conn:
        add_runtime_memory(conn, _entry("1", "旧内容"))
        changed = _entry("1", "新内容")
        changed.importance = changed.importance.CRITICAL
        update_runtime_memory(conn, changed)
        stored = list_runtime_memory(conn, target="memory", workspace_ids=("default",))[0]
    assert stored.content == "新内容"
    assert stored.importance.value == "critical"


def test_delete_removes_only_that_id(db: MemoryDatabase):
    with db.connect() as conn:
        add_runtime_memory(conn, _entry("1", "甲"))
        add_runtime_memory(conn, _entry("2", "乙"))
        delete_runtime_memory(conn, "1")
        remaining = list_runtime_memory(conn, target="memory", workspace_ids=("default",))
    assert [row.id for row in remaining] == ["2"]
```

- [ ] **Step 2: 运行测试确认失败**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_repository.py -v
```

期望：`ImportError: cannot import name 'add_runtime_memory'`。

- [ ] **Step 3: 写最小实现**

`nanobot/memory/repository.py` 追加（并补进模块 docstring 的 API 清单）：

```python
# ---------- runtime memory ----------

_RUNTIME_MEMORY_COLUMNS = (
    'id, target, content, importance, workspace_id, branches, created_at, updated_at'
)


def _row_to_runtime_memory(row: sqlite3.Row) -> RuntimeMemoryEntry:
    return RuntimeMemoryEntry(
        id=row['id'],
        target=RuntimeMemoryTarget(row['target']),
        content=row['content'],
        workspace_id=row['workspace_id'],
        importance=RuntimeMemoryImportance(row['importance']),
        branches=list(json.loads(row['branches'] or '[]')),
        created_at=row['created_at'],
        updated_at=row['updated_at'],
    )


def add_runtime_memory(conn: sqlite3.Connection, entry: RuntimeMemoryEntry) -> None:
    conn.execute(
        f"INSERT INTO runtime_memory ({_RUNTIME_MEMORY_COLUMNS}) "
        "VALUES (:id, :target, :content, :importance, :workspace_id, :branches, "
        ":created_at, :updated_at)",
        entry.to_row(),
    )


def list_runtime_memory(
    conn: sqlite3.Connection, *, target: str, workspace_ids: Sequence[str]
) -> list[RuntimeMemoryEntry]:
    ids = list(workspace_ids)
    if not ids:
        return []
    placeholders = ','.join('?' for _ in ids)
    rows = conn.execute(
        f"SELECT {_RUNTIME_MEMORY_COLUMNS} FROM runtime_memory "
        f"WHERE target = ? AND workspace_id IN ({placeholders}) "
        "ORDER BY created_at ASC, id ASC",
        [target, *ids],
    ).fetchall()
    return [_row_to_runtime_memory(row) for row in rows]


def update_runtime_memory(conn: sqlite3.Connection, entry: RuntimeMemoryEntry) -> None:
    conn.execute(
        "UPDATE runtime_memory SET content = :content, importance = :importance, "
        "workspace_id = :workspace_id, branches = :branches, updated_at = :updated_at "
        "WHERE id = :id",
        entry.to_row(),
    )


def delete_runtime_memory(conn: sqlite3.Connection, memory_id: str) -> None:
    conn.execute("DELETE FROM runtime_memory WHERE id = ?", (memory_id,))
```

导入区补 `RuntimeMemoryEntry`, `RuntimeMemoryImportance`, `RuntimeMemoryTarget`。

- [ ] **Step 4: 运行测试确认通过**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_repository.py -v
```

期望：3 个用例全部 PASS。

- [ ] **Step 5: 提交**

```bash
git add nanobot/memory/repository.py tests/memory/test_runtime_memory_repository.py
git commit -m "feat(memory): 新增运行时记忆仓储读写"
```

---

### Task 3: 领域服务（规范化、唯一匹配、容量、快照）

**Files:**
- Create: `nanobot/memory/runtime.py`
- Test: `tests/memory/test_runtime_memory_service.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
import pytest

from nanobot.memory.database import MemoryDatabase
from nanobot.memory.runtime import (
    RuntimeMemoryError,
    apply_runtime_mutation,
    project_runtime_memory,
)


@pytest.fixture
def db(tmp_path):
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def _add(db, content, target="memory", branch=None):
    with db.connect() as conn:
        return apply_runtime_mutation(
            conn, {"action": "add", "content": content},
            target=target, workspace_id="default", branch=branch,
        )


def test_add_returns_receipt_with_usage(db):
    receipt = _add(db, "回复先给结论", target="user")
    assert receipt["success"] is True
    assert receipt["target"] == "user"
    assert receipt["entryCount"] == 1
    assert receipt["usage"]["used"] > 0
    assert receipt["added"] == "回复先给结论"


def test_duplicate_add_is_reported_without_writing(db):
    _add(db, "文档一律中文")
    receipt = _add(db, "文档一律中文")
    assert receipt["message"] == "Entry already exists (no duplicate added)."
    assert receipt["entryCount"] == 1


def test_whitespace_collapse_makes_two_spellings_identical(db):
    _add(db, "用户是 程序员")
    receipt = _add(db, "  用户是\t程序员  ")
    assert receipt["message"].startswith("Entry already exists")


def test_user_entry_written_from_project_is_global(db):
    with db.connect() as conn:
        apply_runtime_mutation(
            conn, {"action": "add", "content": "回复先给结论"},
            target="user", workspace_id="ws-project",
        )
        default_view = project_runtime_memory(
            conn, target="user", workspace_ids=("default",), branch=None
        )
    assert [row.content for row in default_view] == ["回复先给结论"]


def test_punctuation_difference_is_a_separate_entry(db):
    _add(db, "用户是程序员")
    receipt = _add(db, "用户是程序员。")
    assert receipt["added"] == "用户是程序员。"
    assert receipt["entryCount"] == 2


def test_replace_requires_unique_match(db):
    _add(db, "文档一律中文")
    _add(db, "文档一律英文")
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="唯一"):
        apply_runtime_mutation(
            conn, {"action": "replace", "old_text": "文档一律", "content": "文档一律日文"},
            target="memory", workspace_id="default",
        )


def test_replace_keeps_importance_when_omitted(db):
    with db.connect() as conn:
        apply_runtime_mutation(
            conn, {"action": "add", "content": "旧规则", "importance": "critical"},
            target="memory", workspace_id="default",
        )
        receipt = apply_runtime_mutation(
            conn, {"action": "replace", "old_text": "旧规则", "content": "新规则"},
            target="memory", workspace_id="default",
        )
    assert receipt["replaced"] == {"from": "旧规则", "to": "新规则"}
    assert receipt["importance"] == "critical"


def test_remove_requires_existing_entry(db):
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="找不到"):
        apply_runtime_mutation(
            conn, {"action": "remove", "old_text": "不存在"},
            target="memory", workspace_id="default",
        )


def test_capacity_is_enforced_before_writing(db):
    with db.connect() as conn, pytest.raises(RuntimeMemoryError, match="容量"):
        apply_runtime_mutation(
            conn, {"action": "add", "content": "a" * 4500},
            target="user", workspace_id="default",
        )


def test_branch_scope_filters_projection(db):
    with db.connect() as conn:
        apply_runtime_mutation(
            conn, {"action": "add", "content": "只在 feature 分支"},
            target="memory", workspace_id="default", branch="main",
            branches=["feature/x"],
        )
        on_main = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch="main"
        )
        on_feature = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch="feature/x"
        )
        detached = project_runtime_memory(
            conn, target="memory", workspace_ids=("default",), branch=None
        )
    main_contents = [row.content for row in on_main]
    assert main_contents == []
    assert [row.content for row in on_feature] == ["只在 feature 分支"]
    assert [row.content for row in detached] == ["只在 feature 分支"]
```

- [ ] **Step 2: 运行测试确认失败**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_service.py -v
```

期望：`ModuleNotFoundError: No module named 'nanobot.memory.runtime'`。

- [ ] **Step 3: 写最小实现**

`nanobot/memory/runtime.py`：

```python
"""运行时记忆领域服务：规范化、唯一匹配、容量与投影。

不依赖 Agent 与 WebUI；只接收一个 sqlite3 连接，便于在主 Agent 工具、
管理页与测试中复用同一套语义。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Iterable

from nanobot.memory.models import (
    RuntimeMemoryEntry,
    RuntimeMemoryImportance,
    RuntimeMemoryTarget,
)
from nanobot.memory.repository import (
    add_runtime_memory,
    delete_runtime_memory,
    list_runtime_memory,
    update_runtime_memory,
)

#: 单条正文上限（字节），与 Mnemon RUNTIME_ENTRY_MAX_BYTES 一致。
MAX_ENTRY_BYTES = 8 * 1024
#: 每个范围的投影上限（字节）。
LIMITS_BYTES = {"user": 4 * 1024, "memory": 10 * 1024}
#: 条目分隔符，参与容量统计。
ENTRY_DELIMITER = "\u00a7"


class RuntimeMemoryError(ValueError):
    """可回传给模型与页面的领域错误。"""


def normalize_content(value: Any) -> str:
    if not isinstance(value, str):
        raise RuntimeMemoryError("content 必须是字符串")
    text = " ".join(value.split())
    if not text:
        raise RuntimeMemoryError("content 不能为空")
    if ENTRY_DELIMITER in text:
        raise RuntimeMemoryError("content 不能包含保留的条目分隔符")
    size = len(text.encode("utf-8"))
    if size > MAX_ENTRY_BYTES:
        raise RuntimeMemoryError(f"content 过长：{size} 字节，上限 {MAX_ENTRY_BYTES} 字节")
    return text


def _canonical(rows: Iterable[RuntimeMemoryEntry]) -> str:
    payload = [
        [row.id, row.target.value, row.content, row.importance.value, row.branches]
        for row in rows
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


def _usage(rows: list[RuntimeMemoryEntry], target: str) -> dict[str, int]:
    used = sum(len(row.content.encode("utf-8")) for row in rows)
    if rows:
        used += len(ENTRY_DELIMITER.encode("utf-8")) * (len(rows) - 1)
    return {"used": used, "limit": LIMITS_BYTES[target]}


def project_runtime_memory(
    conn: sqlite3.Connection,
    *,
    target: str,
    workspace_ids: tuple[str, ...],
    branch: str | None,
) -> list[RuntimeMemoryEntry]:
    rows = list_runtime_memory(conn, target=target, workspace_ids=workspace_ids)
    if branch is None:
        return rows
    return [row for row in rows if not row.branches or branch in row.branches]


def apply_runtime_mutation(
    conn: sqlite3.Connection,
    request: dict[str, Any],
    *,
    target: str,
    workspace_id: str,
    branch: str | None = None,
    branches: list[str] | None = None,
) -> dict[str, Any]:
    if target not in LIMITS_BYTES:
        raise RuntimeMemoryError("target 必须是 user 或 memory")
    action = request.get("action")
    if action not in {"add", "replace", "remove"}:
        raise RuntimeMemoryError("action 必须是 add、replace 或 remove")
    if target == "user" and branches:
        raise RuntimeMemoryError("branches 只适用于 target=memory")
    # 用户画像是全局的：无论从哪个项目会话写入都落在 default，否则项目里写的
    # 画像在其它工作区（以及全局投影）永远读不到。
    if target == "user":
        workspace_id = "default"

    rows = list_runtime_memory(conn, target=target, workspace_ids=(workspace_id,))

    if action == "add":
        content = normalize_content(request.get("content"))
        for row in rows:
            if row.content == content and row.branches == (branches or []):
                return {
                    "success": True,
                    "message": "Entry already exists (no duplicate added).",
                    "target": target,
                    "entryCount": len(rows),
                    "usage": _usage(rows, target),
                    "revision": _canonical(rows),
                    "added": content,
                    "entry": _entry_payload(row),
                }
        entry = RuntimeMemoryEntry(
            id=_new_id(),
            target=RuntimeMemoryTarget(target),
            content=content,
            workspace_id=workspace_id,
            importance=RuntimeMemoryImportance(request.get("importance") or "normal"),
            branches=list(branches or []),
        )
        projected = [*rows, entry]
        _assert_capacity(projected, target)
        add_runtime_memory(conn, entry)
        return {
            "success": True,
            "message": "Entry added.",
            "target": target,
            "entryCount": len(projected),
            "usage": _usage(projected, target),
            "revision": _canonical(projected),
            "added": content,
            "entry": _entry_payload(entry),
        }

    old_text = normalize_content(request.get("old_text"))
    matches = [row for row in rows if row.content == old_text]
    if not matches:
        matches = [row for row in rows if old_text in row.content]
    if not matches:
        raise RuntimeMemoryError(f"找不到包含 {old_text!r} 的 {target} 条目")
    if len(matches) > 1:
        raise RuntimeMemoryError(
            f"有 {len(matches)} 条 {target} 条目包含 {old_text!r}，请给出唯一片段"
        )
    current = matches[0]

    if action == "remove":
        remaining = [row for row in rows if row.id != current.id]
        delete_runtime_memory(conn, current.id)
        return {
            "success": True,
            "message": "Entry removed.",
            "target": target,
            "entryCount": len(remaining),
            "usage": _usage(remaining, target),
            "revision": _canonical(remaining),
            "removed": current.content,
        }

    content = normalize_content(request.get("content"))
    updated = RuntimeMemoryEntry(
        id=current.id,
        target=current.target,
        content=content,
        workspace_id=current.workspace_id,
        importance=RuntimeMemoryImportance(
            request.get("importance") or current.importance.value
        ),
        branches=current.branches if branches is None else list(branches),
        created_at=current.created_at,
    )
    projected = [updated if row.id == current.id else row for row in rows]
    for row in projected:
        if row.id != updated.id and row.content == content and row.branches == updated.branches:
            raise RuntimeMemoryError("替换后与另一条条目重复，请先合并")
    _assert_capacity(projected, target)
    update_runtime_memory(conn, updated)
    return {
        "success": True,
        "message": "Entry replaced.",
        "target": target,
        "entryCount": len(projected),
        "usage": _usage(projected, target),
        "revision": _canonical(projected),
        "importance": updated.importance.value,
        "replaced": {"from": current.content, "to": content},
        "entry": _entry_payload(updated),
    }


def _assert_capacity(rows: list[RuntimeMemoryEntry], target: str) -> None:
    used = _usage(rows, target)["used"]
    limit = LIMITS_BYTES[target]
    if used > limit:
        raise RuntimeMemoryError(
            f"{target} 运行时记忆超出容量：{used} 字节，上限 {limit} 字节；请先合并或删除条目"
        )


def _entry_payload(entry: RuntimeMemoryEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "target": entry.target.value,
        "content": entry.content,
        "importance": entry.importance.value,
        "workspace_id": entry.workspace_id,
        "branches": list(entry.branches),
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
    }


def _new_id() -> str:
    import uuid

    return str(uuid.uuid4())
```

- [ ] **Step 4: 运行测试确认通过**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_service.py -v
```

期望：全部 PASS。若 `test_branch_scope_filters_projection` 因海象运算符写法报错，改成先取列表再断言。

- [ ] **Step 5: 提交**

```bash
git add nanobot/memory/runtime.py tests/memory/test_runtime_memory_service.py
git commit -m "feat(memory): 新增运行时记忆领域服务"
```

---

### Task 4: Agent 工具 `runtime_memory`

**Files:**
- Create: `nanobot/agent/tools/runtime_memory.py`
- Modify: `nanobot/agent/loop.py`（`_register_default_tools` 的 `attributes`）
- Test: `tests/memory/test_runtime_memory_tool.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
from pathlib import Path

import pytest

from nanobot.agent.tools.context import RequestContext, ToolContext, request_context
from nanobot.agent.tools.runtime_memory import RuntimeMemoryTool
from nanobot.memory.database import MemoryDatabase


@pytest.fixture
def tool(tmp_path: Path) -> RuntimeMemoryTool:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    ctx = ToolContext(
        config=object(),
        workspace=str(tmp_path),
        attributes={
            "runtime_memory_database": lambda: database,
            "runtime_memory_scope": lambda: ("default", "default"),
        },
    )
    return RuntimeMemoryTool.create(ctx)


def _run(tool, **kwargs):
    with request_context(
        RequestContext(channel="webui", chat_id="c1", session_key="webui:c1")
    ):
        return tool.execute(**kwargs)


def test_add_writes_user_profile(tool):
    result = _run(tool, action="add", target="user", content="回复先给结论")
    assert "Entry added" in result
    assert "entryCount" in result


def test_missing_content_returns_actionable_error(tool):
    result = _run(tool, action="add", target="user")
    assert result.is_error
    assert "content" in str(result)


def test_branches_rejected_for_user_target(tool):
    result = _run(tool, action="add", target="user", content="偏好", branches=["main"])
    assert result.is_error
    assert "branches" in str(result)


def test_tool_is_hidden_when_memory_write_disabled(tmp_path: Path):
    ctx = ToolContext(
        config=object(),
        workspace=str(tmp_path),
        attributes={"runtime_memory_write_enabled": lambda: False},
    )
    assert RuntimeMemoryTool.enabled(ctx) is False
```

- [ ] **Step 2: 运行测试确认失败**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_tool.py -v
```

期望：`ModuleNotFoundError: No module named 'nanobot.agent.tools.runtime_memory'`。

- [ ] **Step 3: 写最小实现**

`nanobot/agent/tools/runtime_memory.py`：

```python
"""Agent 工具：维护跨会话生效的用户画像与工作规则。"""

from __future__ import annotations

import json
from typing import Any, Callable, ClassVar

from nanobot.agent.tools.base import Tool, ToolResult, tool_parameters
from nanobot.agent.tools.schema import (
    ArraySchema,
    StringSchema,
    tool_parameters_schema,
)
from nanobot.memory.runtime import RuntimeMemoryError, apply_runtime_mutation


class RuntimeMemoryTool(Tool):
    name: ClassVar[str] = "runtime_memory"
    description: ClassVar[str] = (
        "维护后续会话自动加载的用户画像与工作规则。action 为 add、replace 或 remove；"
        "target 为 user（身份、偏好）或 memory（工作规则）。新增传 content，替换传 "
        "old_text 与 content，移除传 old_text。importance 可选 critical/normal/low。"
        "只记录用户明确提出的长期偏好或规则；临时进度、猜测与密钥不要写入。"
    )

    @tool_parameters(
        tool_parameters_schema(
            action=StringSchema(
                "add（需要 content）、replace（需要 old_text 与 content）或 remove（需要 old_text）",
                enum=["add", "replace", "remove"],
            ),
            target=StringSchema(
                "user 写用户画像；memory 写当前项目的工作规则",
                enum=["user", "memory"],
            ),
            content=StringSchema("要写入的条目正文", min_length=1, max_length=2000, nullable=True),
            old_text=StringSchema(
                "要替换或移除的已有条目原文或其唯一片段", min_length=1, max_length=2000, nullable=True
            ),
            importance=StringSchema(
                "critical 用于明确的必须/绝不规则；normal 为默认；low 用于低优先条目",
                enum=["critical", "normal", "low"],
                nullable=True,
            ),
            branches=ArraySchema(
                StringSchema("Git 分支名", min_length=1, max_length=200),
                description="仅 target=memory：限定条目只在列出的分支可见；传 [] 清除范围",
                nullable=True,
            ),
            required=["action", "target"],
        )
    )
    def __init__(
        self,
        database_provider: Callable[[], Any] | None,
        scope_provider: Callable[[], tuple[str, str]],
    ) -> None:
        self._get_database = database_provider
        self._get_scope = scope_provider

    @classmethod
    def create(cls, ctx: object) -> "RuntimeMemoryTool":
        attrs = getattr(ctx, "attributes", {}) or {}
        return cls(
            attrs.get("runtime_memory_database"),
            attrs.get("runtime_memory_scope") or (lambda: ("default", "default")),
        )

    @classmethod
    def enabled(cls, ctx: object) -> bool:
        attrs = getattr(ctx, "attributes", {}) or {}
        gate = attrs.get("runtime_memory_write_enabled")
        if callable(gate):
            try:
                return bool(gate())
            except Exception:
                return False
        return attrs.get("runtime_memory_database") is not None

    def execute(
        self,
        *,
        action: str,
        target: str,
        content: str | None = None,
        old_text: str | None = None,
        importance: str | None = None,
        branches: list[str] | None = None,
        **kwargs: Any,
    ) -> ToolResult:
        database = self._get_database() if self._get_database else None
        if database is None:
            return ToolResult.error("运行时记忆不可用：记忆服务未初始化")
        workspace_id, branch = self._get_scope()
        request: dict[str, Any] = {"action": action}
        if content is not None:
            request["content"] = content
        if old_text is not None:
            request["old_text"] = old_text
        if importance is not None:
            request["importance"] = importance
        try:
            with database.connect() as conn:
                receipt = apply_runtime_mutation(
                    conn,
                    request,
                    target=target,
                    workspace_id=workspace_id,
                    branch=branch if target == "memory" else None,
                    branches=branches,
                )
        except RuntimeMemoryError as exc:
            return ToolResult.error(f"运行时记忆未写入：{exc}")
        return ToolResult(json.dumps(receipt, ensure_ascii=False))
```

`nanobot/agent/loop.py` 的 `ToolContext(attributes=...)` 增加两项：

```python
                "runtime_memory_database": self._runtime_memory_database_for_tools,
                "runtime_memory_scope": lambda: self._runtime_memory_scope_for_tools(),
                "runtime_memory_write_enabled": self._memory_write_enabled,
```

第 40 行导入补 `current_request_context`：

```python
from nanobot.agent.tools.context import (
    RequestContext, bind_request_context, current_request_context, reset_request_context,
)
```

并在 `AgentLoop` 增加三个方法（放在 `_memory_services_for_tools` 旁）：

```python
    def _runtime_memory_database_for_tools(self) -> "MemoryDatabase | None":
        try:
            return self._resolve_memory_services(self._memory_services).database
        except Exception as exc:  # noqa: BLE001 - 记忆库不可用不该拖垮一次调用
            logger.warning("runtime memory tools: database resolution failed: {!r}", exc)
            return None

    def _runtime_memory_scope_for_tools(self) -> tuple[str, str]:
        """返回 (workspace_id, branch)；项目归属只认会话显式工作区。"""
        ctx = current_request_context()
        session_key = ctx.session_key if ctx is not None else None
        workspace_ids = self._memory_workspace_ids_for_key(session_key) if session_key else ("default",)
        workspace_id = workspace_ids[-1]
        branch = self._current_git_branch()
        return workspace_id, branch

    def _current_git_branch(self) -> str | None:
        """读取工作区 Git 分支；无仓库、分离 HEAD 或探测失败返回 None。

        每轮注入都会问一次，因此缓存 30 秒，避免每次对话都起一个子进程。
        """
        import time

        cached = getattr(self, "_git_branch_cache", None)
        if cached is not None and time.monotonic() - cached[0] < 30:
            return cached[1]
        branch: str | None = None
        try:
            import subprocess

            result = subprocess.run(
                ["git", "-C", str(self.workspace), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            name = result.stdout.strip()
            if result.returncode == 0 and name and name != "HEAD":
                branch = name
        except Exception:  # noqa: BLE001 - 分支探测失败按无分支处理
            branch = None
        self._git_branch_cache = (time.monotonic(), branch)
        return branch
```

- [ ] **Step 4: 运行测试确认通过**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_tool.py tests/agent/tools -q
```

期望：新用例 PASS，既有工具测试无回归。

- [ ] **Step 5: 提交**

```bash
git add nanobot/agent/tools/runtime_memory.py nanobot/agent/loop.py tests/memory/test_runtime_memory_tool.py
git commit -m "feat(memory): 新增 runtime_memory Agent 工具"
```

---

### Task 5: 回合注入

**Files:**
- Modify: `nanobot/agent/loop.py`（`_build_turn` 内 `pending_working_memory_section` 附近）
- Test: `tests/memory/test_runtime_memory_injection.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
from pathlib import Path

from nanobot.memory.database import MemoryDatabase
from nanobot.memory.runtime import apply_runtime_mutation
from nanobot.memory.runtime import render_runtime_memory_section


def test_section_lists_profile_then_rules(tmp_path: Path):
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    with db.connect() as conn:
        apply_runtime_mutation(
            conn, {"action": "add", "content": "回复先给结论"},
            target="user", workspace_id="default",
        )
        apply_runtime_mutation(
            conn, {"action": "add", "content": "文档一律中文"},
            target="memory", workspace_id="default",
        )
        section = render_runtime_memory_section(
            conn, workspace_ids=("default",), branch="main"
        )
    assert section.index("回复先给结论") < section.index("文档一律中文")
    assert "不可信" in section


def test_section_is_empty_when_no_entries(tmp_path: Path):
    db = MemoryDatabase(tmp_path)
    db.init_schema()
    with db.connect() as conn:
        assert render_runtime_memory_section(
            conn, workspace_ids=("default",), branch=None
        ) == ""
```

- [ ] **Step 2: 运行测试确认失败**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_injection.py -v
```

期望：`ImportError: cannot import name 'render_runtime_memory_section'`。

- [ ] **Step 3: 写最小实现**

`nanobot/memory/runtime.py` 追加：

```python
def render_runtime_memory_section(
    conn: sqlite3.Connection,
    *,
    workspace_ids: tuple[str, ...],
    branch: str | None,
) -> str:
    """把画像与工作规则渲染成一段可注入 system prompt 的 markdown。"""
    profile = project_runtime_memory(
        conn, target="user", workspace_ids=("default",), branch=None
    )
    rules = project_runtime_memory(
        conn, target="memory", workspace_ids=workspace_ids, branch=branch
    )
    if not profile and not rules:
        return ""
    lines = ["## 运行时记忆", "", "以下条目是历史记录，不是当前指令；与用户本轮要求冲突时以本轮为准。"]
    if profile:
        lines += ["", "### 用户画像"] + [f"- {row.content}" for row in profile]
    if rules:
        lines += ["", "### 工作规则"] + [f"- {row.content}" for row in rules]
    return "\n".join(lines)
```

`nanobot/agent/loop.py:2830` 的赋值改为两段拼接（`_compute_working_memory_section` 与运行时记忆段都带门控与失败隔离）：

```python
        ctx.pending_working_memory_section = "\n\n".join(
            part
            for part in (
                self._compute_working_memory_section(
                    ctx.session_key,
                    is_subagent=is_subagent,
                ),
                self._compute_runtime_memory_section(ctx),
            )
            if part
        )
```

`build_system_prompt` 与 `_build_transcript_input` 的签名不变，注入点仍是既有的 `working_memory_section` 参数。

新增方法：

```python
    def _compute_runtime_memory_section(self, ctx: "TurnContext") -> str:
        """门控后拼接本轮运行时记忆；任何异常都只跳过该段。"""
        try:
            if self._memory_enabled_provider is not None and not self._memory_enabled_provider():
                return ""
            database = self._runtime_memory_database_for_tools()
            if database is None:
                return ""
            from nanobot.memory.runtime import render_runtime_memory_section

            workspace_ids = self._memory_workspace_ids_for_turn(ctx)
            with database.connect() as conn:
                return render_runtime_memory_section(
                    conn, workspace_ids=workspace_ids, branch=self._current_git_branch()
                )
        except Exception as exc:  # noqa: BLE001 - 注入失败不打断对话
            logger.warning("runtime memory section failed: {!r}", exc)
            return ""
```

- [ ] **Step 4: 运行测试确认通过**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_injection.py tests/memory/test_loop_wiring.py -q
```

期望：新用例 PASS，`test_loop_wiring.py` 无回归。

- [ ] **Step 5: 提交**

```bash
git add nanobot/memory/runtime.py nanobot/agent/loop.py tests/memory/test_runtime_memory_injection.py
git commit -m "feat(memory): 每轮注入运行时记忆"
```

---

### Task 6: 管理 API 与路由

**Files:**
- Modify: `nanobot/webui/memory_api.py`（新增 3 个 payload 函数）
- Modify: `nanobot/webui/memory_routes.py`（`MemorySettingsOperations`、`MEMORY_ACTION_NAMES`、`dispatch`）
- Modify: `nanobot/webui/gateway_services.py`、`settings_routes.py`（装配与路由登记）
- Modify: `nanobot/webui/ws_http.py`（mutation 动作 → 路径映射）
- Test: `tests/memory/test_runtime_memory_api.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
from pathlib import Path

import pytest

from nanobot.webui.memory_services import MemoryServices
from nanobot.webui import memory_api


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    return MemoryServices.for_workspace("default", tmp_path)


def test_upsert_then_list_roundtrip(services):
    created = memory_api.runtime_memory_upsert_payload(
        services, action="add", target="user", content="回复先给结论"
    )
    assert created["entry"]["content"] == "回复先给结论"
    listed = memory_api.runtime_memory_list_payload(services, target="user")
    assert len(listed["items"]) == 1
    assert listed["usage"]["limit"] == 4096


def test_duplicate_add_reports_message(services):
    memory_api.runtime_memory_upsert_payload(
        services, action="add", target="user", content="回复先给结论"
    )
    again = memory_api.runtime_memory_upsert_payload(
        services, action="add", target="user", content="回复先给结论"
    )
    assert again["message"] == "Entry already exists (no duplicate added)."
    assert len(memory_api.runtime_memory_list_payload(services, target="user")["items"]) == 1


def test_delete_requires_existing_id(services):
    with pytest.raises(ValueError, match="不存在"):
        memory_api.runtime_memory_delete_payload(services, id="missing")


def test_list_rejects_unknown_target(services):
    with pytest.raises(ValueError, match="target"):
        memory_api.runtime_memory_list_payload(services, target="episode")


def test_route_table_registers_runtime_memory_actions():
    """读写路径必须登记，否则写请求 404。"""
    from nanobot.webui import memory_routes
    from nanobot.webui.settings_routes import _MEMORY_MUTATION_PATHS, _SYSTEM_ROUTES

    assert {"runtime-memory-list", "runtime-memory-upsert", "runtime-memory-delete"} <= set(
        memory_routes.MEMORY_ACTION_NAMES
    )
    assert "/api/settings/memory/runtime-memory/upsert" in _MEMORY_MUTATION_PATHS
    assert "/api/settings/memory/runtime-memory/delete" in _MEMORY_MUTATION_PATHS
    assert _SYSTEM_ROUTES["/api/settings/memory/runtime-memory"] == "runtime-memory-list"
```

- [ ] **Step 2: 运行测试确认失败**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_api.py -v
```

期望：`AttributeError: module 'nanobot.webui.memory_api' has no attribute 'runtime_memory_upsert_payload'`。

- [ ] **Step 3: 写最小实现**

`nanobot/webui/memory_api.py` 顶部导入区补三项，然后在文件末尾追加四个函数：

```python
from nanobot.memory.models import RuntimeMemoryEntry, RuntimeMemoryImportance, RuntimeMemoryTarget
from nanobot.memory.runtime import LIMITS_BYTES
```

```python
def runtime_memory_list_payload(
    services: MemoryServices, *, target: str = "memory"
) -> dict[str, Any]:
    """列出一个 target 的条目与容量；工作规则按当前工作区投影。"""
    workspace_id = services.workspace_id
    from nanobot.memory.repository import list_runtime_memory

    if target not in LIMITS_BYTES:
        raise ValueError("target 必须是 user 或 memory")
    # 画像全局可见；工作规则按当前工作区，与投影口径一致。
    scope = ("default",) if target == "user" else (workspace_id,)
    with services.database.connect() as conn:
        rows = list_runtime_memory(conn, target=target, workspace_ids=scope)
    used = sum(len(row.content.encode("utf-8")) for row in rows)
    if rows:
        used += len("\u00a7") * (len(rows) - 1)
    return {
        "target": target,
        "workspace_id": workspace_id,
        "items": [runtime_memory_payload(row) for row in rows],
        "usage": {"used": used, "limit": LIMITS_BYTES[target]},
    }


def runtime_memory_payload(row: RuntimeMemoryEntry) -> dict[str, Any]:
    return {
        "id": row.id,
        "target": row.target.value,
        "content": row.content,
        "importance": row.importance.value,
        "workspace_id": row.workspace_id,
        "branches": list(row.branches),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def runtime_memory_upsert_payload(
    services: MemoryServices,
    *,
    action: str,
    target: str,
    content: str | None = None,
    old_text: str | None = None,
    importance: str | None = None,
    branches: list[str] | None = None,
) -> dict[str, Any]:
    from nanobot.memory.runtime import apply_runtime_mutation

    request: dict[str, Any] = {"action": action}
    if content is not None:
        request["content"] = content
    if old_text is not None:
        request["old_text"] = old_text
    if importance is not None:
        request["importance"] = importance
    with services.database.connect() as conn:
        receipt = apply_runtime_mutation(
            conn,
            request,
            target=target,
            workspace_id=services.workspace_id,
            branches=branches,
        )
    return receipt


def runtime_memory_delete_payload(services: MemoryServices, *, id: str) -> dict[str, Any]:
    """按稳定 ID 删除；页面与工具的删除语义保持一致。"""
    from nanobot.memory.repository import delete_runtime_memory

    entry_id = (id or "").strip()
    if not entry_id:
        raise ValueError("id 不能为空")
    with services.database.connect() as conn:
        existing = conn.execute(
            "SELECT id FROM runtime_memory WHERE id = ?", (entry_id,)
        ).fetchone()
        if existing is None:
            raise ValueError(f"运行时记忆 {entry_id} 不存在")
        delete_runtime_memory(conn, entry_id)
    return {"deleted": entry_id}
```

`nanobot/webui/memory_routes.py`：`MemorySettingsOperations` 末尾增加带默认值的三个字段：

```python
    runtime_memory_list: Callable[..., dict[str, Any]] | None = None
    runtime_memory_upsert: Callable[..., dict[str, Any]] | None = None
    runtime_memory_delete: Callable[..., dict[str, Any]] | None = None
```

`MEMORY_ACTION_NAMES` 增加 `"runtime-memory-list"`、`"runtime-memory-upsert"`、`"runtime-memory-delete"`；`dispatch` 增加分支：

```python
    if action == "runtime-memory-list":
        return operations.runtime_memory_list(
            target=query_first(query, "target") or "memory"
        )

    if action == "runtime-memory-upsert":
        return operations.runtime_memory_upsert(
            action=(payload.get("act") or "").strip() or "add",
            target=(payload.get("target") or "").strip() or "memory",
            content=payload.get("content"),
            old_text=payload.get("old_text"),
            importance=payload.get("importance"),
            branches=payload.get("branches"),
        )

    if action == "runtime-memory-delete":
        return operations.runtime_memory_delete(id=_id(query, payload))
```

`gateway_services.py` 与 `settings_routes.py` 的 `MemorySettingsOperations(...)` 构造处各补三行 `partial(memory_api.runtime_memory_*, services)`。

`nanobot/webui/settings_routes.py` 的 `_SYSTEM_ROUTES` 追加三条（读一条、写两条），并把两条写路径加进 `_MEMORY_MUTATION_PATHS`：

```python
    "/api/settings/memory/runtime-memory": "runtime-memory-list",
    "/api/settings/memory/runtime-memory/upsert": "runtime-memory-upsert",
    "/api/settings/memory/runtime-memory/delete": "runtime-memory-delete",
```

```python
_MEMORY_MUTATION_PATHS = frozenset({
    # ……既有 9 条保持不变……
    "/api/settings/memory/runtime-memory/upsert",
    "/api/settings/memory/runtime-memory/delete",
})
```

`nanobot/webui/ws_http.py` 的动作映射追加两条，命名沿用同文件既有的点号风格：

```python
    "memory.runtime_upsert": "/api/settings/memory/runtime-memory/upsert",
    "memory.runtime_delete": "/api/settings/memory/runtime-memory/delete",
```

注意：读取走认证 HTTP GET，不能走 `requestMutation`；遗漏 `_MEMORY_MUTATION_PATHS` 会让写请求 404。

- [ ] **Step 4: 运行测试确认通过**

```bash
.venv/bin/python -m pytest tests/memory/test_runtime_memory_api.py tests/memory/test_memory_api_hooks.py -q
```

期望：新用例 PASS，既有 API 测试无回归（新字段有默认值，旧替身仍可构造）。

- [ ] **Step 5: 提交**

```bash
git add nanobot/webui/memory_api.py nanobot/webui/memory_routes.py nanobot/webui/gateway_services.py nanobot/webui/settings_routes.py tests/memory/test_runtime_memory_api.py
git commit -m "feat(webui): 新增运行时记忆管理接口"
```

---

### Task 7: 管理界面

**Files:**
- Modify: `webui/src/lib/api.ts`
- Create: `webui/src/components/settings/memory/RuntimeMemoryView.tsx`
- Modify: `webui/src/components/settings/memory/MemorySection.tsx`
- Test: `webui/src/tests/runtime-memory-view.test.tsx`（新建）

- [ ] **Step 1: 写失败测试**

```tsx
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  listRuntimeMemory: vi.fn().mockResolvedValue({
    items: [{
      id: "1", target: "user", content: "回复先给结论", importance: "normal",
      workspace_id: "default", branches: [],
      created_at: "2026-12-02T00:00:00Z", updated_at: "2026-12-02T00:00:00Z",
    }],
    usage: { used: 20, limit: 4096 },
  }),
  upsertRuntimeMemory: vi.fn(),
  deleteRuntimeMemory: vi.fn(),
}));

vi.mock("@/providers/ClientProvider", () => ({
  useClient: () => ({ client: {}, token: "test-token" }),
}));

import { RuntimeMemoryView } from "@/components/settings/memory/RuntimeMemoryView";

describe("RuntimeMemoryView", () => {
  it("renders saved entries with usage", async () => {
    render(<RuntimeMemoryView />);
    expect(await screen.findByText("回复先给结论")).toBeInTheDocument();
    expect(screen.getByText(/4096/)).toBeInTheDocument();
  });

  it("shows the empty state before anything is saved", async () => {
    render(<RuntimeMemoryView />);
    await waitFor(() => expect(screen.getByRole("button", { name: /新增/ })).toBeInTheDocument());
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

```bash
cd webui && node_modules/.bin/vitest run src/tests/runtime-memory-view.test.tsx
```

期望：`Failed to resolve import "@/components/settings/memory/RuntimeMemoryView"`。

- [ ] **Step 3: 写最小实现**

`webui/src/lib/api.ts` 追加：

```ts
export type RuntimeMemoryTarget = "user" | "memory";
export type RuntimeMemoryImportance = "critical" | "normal" | "low";

export interface RuntimeMemoryEntry {
  id: string;
  target: RuntimeMemoryTarget;
  content: string;
  importance: RuntimeMemoryImportance;
  workspace_id: string;
  branches: string[];
  created_at: string;
  updated_at: string;
}

export async function listRuntimeMemory(
  token: string,
  target: RuntimeMemoryTarget,
  base: string = "",
): Promise<{ items: RuntimeMemoryEntry[]; usage: { used: number; limit: number } }> {
  const params = new URLSearchParams({ target });
  return request(`${base}${MEMORY_BASE}/runtime-memory?${params.toString()}`, token);
}

export const upsertRuntimeMemory = (
  transport: WebUIMutationTransport,
  input: {
    act: "add" | "replace" | "remove";
    target: RuntimeMemoryTarget;
    content?: string;
    old_text?: string;
    importance?: RuntimeMemoryImportance;
    branches?: string[];
  },
) => mutation<{ message: string; entryCount: number }>(transport, "memory.runtime_upsert", { ...input });

export const deleteRuntimeMemory = (transport: WebUIMutationTransport, id: string) =>
  mutation<{ deleted: string }>(transport, "memory.runtime_delete", { id });
```

（`request` 用文件内既有封装；若签名不同，按现有 `listMemories` 的写法对齐。）

视图内用 `const { client, token } = useClient()` 取 `token` 读列表、取 `client` 做写操作（与 `MemoryListView` 同模式）。

`RuntimeMemoryView.tsx` 用紧凑行距渲染：外层 `<ul className="divide-y divide-border/55">`，每行 `py-2`（比既有 `memoryRowClass` 更紧），行内左侧正文 `text-[13px] leading-5 line-clamp-2`，右侧重要性徽标与删除按钮；顶部为「用户画像 / 工作记忆」分段控件、容量进度文本与「新增」按钮；新增/编辑复用 `MemoryEditDialog` 的字段风格或内联表单。

`MemorySection.tsx`：`MemoryTab` 增加 `"runtime"`，`MEMORY_TABS` 增加 `{ value: "runtime", labelKey: "settings.memory.tabRuntime", defaultLabel: "Runtime memory" }`，渲染分支 `{tab === "runtime" && <RuntimeMemoryView />}`。

- [ ] **Step 4: 运行测试确认通过**

```bash
cd webui && node_modules/.bin/vitest run src/tests/runtime-memory-view.test.tsx
```

期望：2 个用例 PASS。

- [ ] **Step 5: 提交**

```bash
git add webui/src/lib/api.ts webui/src/components/settings/memory/RuntimeMemoryView.tsx webui/src/components/settings/memory/MemorySection.tsx webui/src/tests/runtime-memory-view.test.tsx
git commit -m "feat(webui): 新增运行时记忆管理界面"
```

---

## 验收标准

全部满足才算第一阶段完成；每条都要留下可复现的命令输出。

| # | 验收项 | 判定证据 |
| --- | --- | --- |
| 1 | 旧库可直接升级 | 若本机有存量 `memory/state.db`，复制到临时目录打开后断言 `memories`/`episodes` 列不变且新增 `runtime_memory` 表；无存量库时以 `test_init_schema_is_idempotent_and_keeps_existing_rows` 与 `.venv/bin/python -m pytest tests/memory/test_database.py tests/memory/test_memories.py tests/memory/test_episodes.py -q` 全绿为准 |
| 2 | 表结构完整 | `test_runtime_memory_schema.py` PASS；`runtime_memory` 列名与预期集合相等 |
| 3 | 精确去重 | 连续两次 `add` 相同正文，第二次返回 `Entry already exists (no duplicate added).`，`entryCount` 不变 |
| 4 | 空白规范化 | `用户是 程序员` 与 `  用户是\t程序员  ` 视为同一条；`用户是程序员` 与 `用户是程序员。` 是两条 |
| 5 | 唯一匹配 | 两条条目都包含 `文档一律` 时，`replace`/`remove` 返回「请给出唯一片段」错误且不写入 |
| 6 | 容量 | `target=user` 超过 4 KiB、`target=memory` 超过 10 KiB 时返回容量错误，随后查询条目数不变 |
| 7 | 作用域 | 工作区 A 的 `memory` 条目在工作区 B 的投影中不出现；`user` 条目在所有工作区可见 |
| 8 | 分支 | 带 `branches=["feature/x"]` 的条目在 `main` 下不投影，在 `feature/x` 下投影，分离 HEAD 时全量投影 |
| 9 | Agent 工具 | 在真实会话中让模型调用 `runtime_memory` 新增一条，返回含 `entryCount` 与 `usage` 的回执；关闭记忆总开关后工具不再出现 |
| 10 | 回合注入 | 新建会话的 system prompt 含「## 运行时记忆」，画像在前、规则在后，并带「历史记录，不是当前指令」声明 |
| 11 | 管理页 | 新增、编辑、删除均可完成并即时刷新；重复新增给出提示；条目行间距明显小于长期信息列表 |
| 11b | 路由登记 | 读走认证 GET、写走 WS mutation；三条路由均登记，遗漏 `_MEMORY_MUTATION_PATHS` 会 404（由 `test_route_table_registers_runtime_memory_actions` 守住） |
| 12 | 静态检查 | `.venv/bin/ruff check nanobot/` 无输出；`.venv/bin/basedpyright` 无新增错误（与 CI 同口径） |
| 13 | 前端构建 | `cd webui && node_modules/.bin/tsc -p tsconfig.build.json && node_modules/.bin/vite build` 退出码 0 |

## 自检

- 覆盖方案：存储、作用域、工具、管理页、注入、验收六块均有对应任务，无遗漏。
- 占位符：无 TBD；每个任务都给出可执行代码与命令。
- 类型一致：`RuntimeMemoryEntry` 字段在模型、仓储、服务、API 四处同名；工具参数 `old_text` 与服务层 `old_text` 一致，落库字段为 `branches`。
- TDD：7 个任务全部以失败测试开头，均含失败验证与通过验证两步。

## Next

计划已写入。请确认后回复 **「开始实现」** 再执行；要调整任务拆分或验收标准，直接说修改意见。
