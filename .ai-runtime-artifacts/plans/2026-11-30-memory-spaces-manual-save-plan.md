# 记忆空间与「保存为记忆」实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在知序现有 SQLite 记忆链路上落地记忆空间容器、按空间筛选、以及聊天气泡底部脑图标的「保存为记忆」入口。

**Architecture:** 空间是工作区内的逻辑容器（`memory_spaces` 表），`memories.space_id` 指向容器；未指定时归入工作区默认空间。写入仍走 `memory_api.create_memory`，手动保存只在 `metadata.provenance` 上标注来源消息。前端在记忆中心新增「记忆空间」页签，并在助手消息操作栏加脑图标对话框。

**Tech Stack:** Python 3.11 / SQLite / pytest；React + TypeScript / vitest / lucide-react。

**TDD Required:** YES（每个任务先写失败测试，再最小实现，再跑通）。

**Scope check:** 本计划只覆盖 spec 增量 1 的「空间容器 + 手动保存 + 记忆菜单」；hot memory 溢出转存、项目档案、两条复盘、配对回测与「本回合技能」行各自拆成后续计划，对应 spec 第 4–7 节。

---

### Task 1: `memory_spaces` 表与 `MemorySpace` 模型

**Files:**
- Modify: `nanobot/memory/models.py`
- Modify: `nanobot/memory/database.py`
- Modify: `nanobot/memory/repository.py`
- Test: `tests/memory/test_memory_spaces.py`

- [ ] **Step 1: 写失败测试**

```python
"""记忆空间容器：建表、默认空间、归属与计数。"""

from pathlib import Path

import pytest

from nanobot.memory.database import MemoryDatabase
from nanobot.memory.models import Memory, MemoryType
from nanobot.memory.repository import (
    add_memory,
    count_memories_by_space,
    ensure_default_space,
    get_memory,
    list_memory_spaces,
)


@pytest.fixture
def db(tmp_path: Path) -> MemoryDatabase:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return database


def _memory(memory_id: str, *, workspace_id: str = "default", space_id: str = "") -> Memory:
    return Memory(
        id=memory_id,
        content=f"内容 {memory_id}",
        created_at="2026-11-30T00:00:00+00:00",
        updated_at="2026-11-30T00:00:00+00:00",
        type=MemoryType.FACT,
        workspace_id=workspace_id,
        space_id=space_id,
    )


def test_ensure_default_space_is_idempotent(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        first = ensure_default_space(conn, "default")
        second = ensure_default_space(conn, "default")
        assert first.id == second.id == "space-default:default"
        assert first.is_default is True
        assert len(list_memory_spaces(conn, "default")) == 1


def test_default_space_backfills_legacy_memories(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        add_memory(conn, _memory("m-legacy"))
        space = ensure_default_space(conn, "default")
        assert get_memory(conn, "m-legacy").space_id == space.id


def test_spaces_are_scoped_to_workspace(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        ensure_default_space(conn, "default")
        ensure_default_space(conn, "proj-a")
        assert {s.workspace_id for s in list_memory_spaces(conn)} == {"default", "proj-a"}
        assert len(list_memory_spaces(conn, "proj-a")) == 1


def test_count_memories_by_space(db: MemoryDatabase) -> None:
    with db.connect() as conn:
        space = ensure_default_space(conn, "default")
        add_memory(conn, _memory("m1", space_id=space.id))
        add_memory(conn, _memory("m2", space_id=space.id))
        assert count_memories_by_space(conn, "default") == {space.id: 2}
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/memory/test_memory_spaces.py -v`
Expected: FAIL，`ImportError: cannot import name 'space_id'` 或 `ensure_default_space`。

- [ ] **Step 3: 最小实现**

`nanobot/memory/models.py` 的 `Memory` 增加 `space_id: str = ''`，`to_row`/`from_row` 同步；新增：

```python
@dataclass
class MemorySpace:
    id: str
    workspace_id: str = 'default'
    name: str = ''
    description: str = ''
    is_default: bool = False
    enabled: bool = True
    created_at: str = field(default_factory=_default_now)
    updated_at: str = field(default_factory=_default_now)

    def to_row(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'workspace_id': self.workspace_id,
            'name': self.name,
            'description': self.description,
            'is_default': 1 if self.is_default else 0,
            'enabled': 1 if self.enabled else 0,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }
```

`database.py`：`_SCHEMA_VERSION = "4"`，`_SCHEMA_STATEMENTS` 增加 `memory_spaces` 建表与 `idx_memory_spaces_workspace`；`init_schema` 里 `ALTER TABLE memories ADD COLUMN space_id TEXT NOT NULL DEFAULT ''`（用 `PRAGMA table_info(memories)` 判断），并补 `idx_memories_space`。

`repository.py`：`_INSERT_MEMORY_SQL` 和 `_SELECT_MEMORY_COLUMNS` 增加 `space_id`，`_row_to_memory` 读 `row['space_id'] or ''`；新增 `add_memory_space`、`get_memory_space`、`list_memory_spaces`、`default_space_id`、`ensure_default_space`、`update_memory_space`、`count_memories_by_space`、`move_memory_to_space`。`ensure_default_space` 在同事务里把该工作区 `space_id=''` 的行回填到默认空间。

- [ ] **Step 4: 运行确认通过**

Run: `pytest tests/memory/test_memory_spaces.py -v`
Expected: PASS（4 passed）。

- [ ] **Step 5: 提交**

```bash
git add nanobot/memory/models.py nanobot/memory/database.py nanobot/memory/repository.py tests/memory/test_memory_spaces.py
git commit -m "feat(memory): add memory space container and legacy backfill"
```

---

### Task 2: 空间读写接口与路由接线

**Files:**
- Modify: `nanobot/webui/memory_api.py`
- Modify: `nanobot/webui/memory_routes.py`
- Modify: `nanobot/webui/settings_routes.py`
- Modify: `nanobot/webui/gateway_services.py`
- Modify: `nanobot/webui/ws_http.py`
- Test: `tests/webui/test_memory_spaces_api.py`

- [ ] **Step 1: 写失败测试**

```python
"""记忆空间 WebUI 接口：列空间、建空间、改空间、按空间筛记忆。"""

from functools import partial
from pathlib import Path

import pytest

from nanobot.memory.database import MemoryDatabase
from nanobot.webui import memory_api
from nanobot.webui.memory_routes import MemorySettingsHandler, MemorySettingsOperations
from nanobot.webui.memory_services import MemoryServices
from nanobot.webui.settings_contracts import SettingsRequest, WebUISettingsError


@pytest.fixture
def services(tmp_path: Path) -> MemoryServices:
    database = MemoryDatabase(tmp_path)
    database.init_schema()
    return MemoryServices(workspace_id="default", database=database)


def _ops(services: MemoryServices) -> MemorySettingsOperations:
    return MemorySettingsOperations(
        list_memories=partial(memory_api.list_memories_payload, services),
        search_memories=partial(memory_api.search_memories_payload, services),
        fetch_memory=partial(memory_api.fetch_memory_payload, services),
        list_episodes=partial(memory_api.list_episodes_payload, services),
        fetch_episode=partial(memory_api.fetch_episode_payload, services),
        fetch_scratchpad=partial(memory_api.scratchpad_payload, services),
        fetch_stats=partial(memory_api.stats_payload, services),
        create_memory=partial(memory_api.create_memory, services),
        update_memory=partial(memory_api.update_memory, services),
        delete_memory=partial(memory_api.delete_memory, services),
        update_episode=partial(memory_api.update_episode, services),
        delete_episode=partial(memory_api.delete_episode, services),
        save_scratchpad=partial(memory_api.save_scratchpad, services),
        reindex_vector=partial(memory_api.reindex_vector, services),
        sync_vector=partial(memory_api.sync_vector, services),
        refresh_memory_md=partial(memory_api.refresh_memory_md, services),
        get_memory_md_content=partial(memory_api.get_memory_md_content, services),
        list_spaces=partial(memory_api.list_spaces_payload, services),
        create_space=partial(memory_api.create_space, services),
        update_space=partial(memory_api.update_space, services),
    )


def test_list_spaces_seeds_default(services: MemoryServices) -> None:
    result = memory_api.list_spaces_payload(services)
    assert result["default_space_id"] == "space-default:default"
    assert result["spaces"][0]["name"] == "默认空间"
    assert result["spaces"][0]["memory_count"] == 0


def test_create_space_rejects_blank_name(services: MemoryServices) -> None:
    with pytest.raises(WebUISettingsError):
        memory_api.create_space(services, name="   ")


def test_create_and_update_space(services: MemoryServices) -> None:
    created = memory_api.create_space(services, name="项目复盘", description="决策与教训")
    space_id = created["space"]["id"]
    updated = memory_api.update_space(services, space_id=space_id, name="复盘", enabled=False)
    assert updated["space"]["name"] == "复盘"
    assert updated["space"]["enabled"] is False


def test_memory_create_with_space_and_list_filter(services: MemoryServices) -> None:
    space = memory_api.create_space(services, name="项目 A")["space"]
    memory_api.create_memory(services, content="记住 A 的端口", space=space["id"])
    memory_api.create_memory(services, content="记住 B 的端口", space=None)
    filtered = memory_api.list_memories_payload(services, space=space["id"])
    assert [item["content"] for item in filtered["items"]] == ["记住 A 的端口"]
    assert filtered["items"][0]["space_id"] == space["id"]


def test_memory_create_unknown_space_is_404(services: MemoryServices) -> None:
    with pytest.raises(WebUISettingsError) as exc:
        memory_api.create_memory(services, content="x", space="missing")
    assert exc.value.status == 404


def test_handler_routes_space_actions(services: MemoryServices) -> None:
    handler = MemorySettingsHandler(_ops(services))
    listed = handler.handle("memory-spaces", SettingsRequest(query={}, payload={}))
    assert listed.ok is True
    created = handler.handle(
        "memory-space-create",
        SettingsRequest(query={}, payload={"name": "研究"}),
    )
    assert created.ok is True and created.payload["space"]["name"] == "研究"
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/webui/test_memory_spaces_api.py -v`
Expected: FAIL，`AttributeError: module ... has no attribute 'list_spaces_payload'`。

- [ ] **Step 3: 最小实现**

`memory_api.py`：`_space_payload`、`list_spaces_payload`（确保默认空间）、`create_space`（去空白、1–60 字符、同工作区重名 409）、`update_space`（404/默认空间不可停用）；`create_memory(..., space=None)` 解析空间并写 `metadata['provenance']['space_id']`；`memory_payload` 增加 `space_id`；`list_memories_payload`/`search_memories_payload` 增加 `space` 参数并在 Python 侧过滤。`Memory` 写入用 `memory.space_id`。

`memory_routes.py`：`MemorySettingsOperations` 追加 `list_spaces/create_space/update_space`（默认 None）；动作名 `memory-spaces`、`memory-space-create`、`memory-space-update`；`memory-list`/`memory-search` 透传 `space`；`memory-create` 透传 `space`。

`settings_routes.py`：路径表加 `/api/settings/memory/spaces`、`/spaces/create`、`/spaces/update`；`ws_http.py` 加 `memory.space.create`/`memory.space.update` 映射；`gateway_services.py` 接线三个新 callable。

- [ ] **Step 4: 运行确认通过**

Run: `pytest tests/webui/test_memory_spaces_api.py tests/webui/test_memory_routes.py -v`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add nanobot/webui/memory_api.py nanobot/webui/memory_routes.py nanobot/webui/settings_routes.py nanobot/webui/gateway_services.py nanobot/webui/ws_http.py tests/webui/test_memory_spaces_api.py
git commit -m "feat(webui): expose memory space read/write API"
```

---

### Task 3: 前端空间客户端与记忆空间页签

**Files:**
- Modify: `webui/src/lib/types.ts`
- Modify: `webui/src/lib/api.ts`
- Modify: `webui/src/components/settings/memory/MemorySection.tsx`
- Create: `webui/src/components/settings/memory/MemorySpacesPanel.tsx`
- Modify: `webui/src/components/settings/memory/MemoryListView.tsx`
- Test: `webui/src/tests/memory-spaces.test.tsx`

- [ ] **Step 1: 写失败测试**

```tsx
import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MemorySpacesPanel } from "@/components/settings/memory/MemorySpacesPanel";

vi.mock("@/lib/api", () => ({
  listMemorySpaces: vi.fn(async () => ({
    spaces: [{ id: "space-default:default", name: "默认空间", memory_count: 2, is_default: true, enabled: true }],
    default_space_id: "space-default:default",
  })),
  createMemorySpace: vi.fn(async () => ({ space: { id: "s1", name: "研究" } })),
}));

describe("MemorySpacesPanel", () => {
  it("renders spaces with counts", async () => {
    render(<MemorySpacesPanel token="t" onSelectSpace={() => {}} />);
    expect(await screen.findByText("默认空间")).toBeTruthy();
    expect(screen.getByText("2 条记忆")).toBeTruthy();
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd webui && bun run test -- memory-spaces`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 最小实现**

`types.ts` 增加 `MemorySpace` 与 `MemorySpaceListResult`；`MemoryPayload` 增加 `space_id?: string`；`api.ts` 增加 `listMemorySpaces`（GET `/api/settings/memory/spaces`）、`createMemorySpace`/`updateMemorySpace`（`mutation` + `memory.space.create|update`）；`listMemories` 支持 `space`。

`MemorySpacesPanel.tsx`：卡片列表（名称、描述、记忆条数、默认徽标）、新建空间内联表单、选中回调。`MemorySection.tsx`：页签改为 `spaces / semantic / episode / relation`，`spaces` 默认页；选中空间后把 `space` 传给 `MemoryListView`。`MemoryListView.tsx`：把 `space` 透传到 `listMemories` 并在筛选栏显示当前空间。

- [ ] **Step 4: 运行确认通过**

Run: `cd webui && bun run test -- memory-spaces`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add webui/src/lib/types.ts webui/src/lib/api.ts webui/src/components/settings/memory webui/src/tests/memory-spaces.test.tsx
git commit -m "feat(webui): add memory spaces tab and client"
```

---

### Task 4: 助手消息「保存为记忆」

**Files:**
- Create: `webui/src/components/thread/SaveMemoryDialog.tsx`
- Modify: `webui/src/components/MessageBubble.tsx`
- Test: `webui/src/tests/save-memory-dialog.test.tsx`

- [ ] **Step 1: 写失败测试**

```tsx
import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SaveMemoryDialog } from "@/components/thread/SaveMemoryDialog";

const createMemory = vi.fn(async () => ({ memory: { id: "m1" } }));
vi.mock("@/lib/api", () => ({
  listMemorySpaces: vi.fn(async () => ({ spaces: [], default_space_id: "" })),
  createMemory: (...args: unknown[]) => createMemory(...args),
}));

describe("SaveMemoryDialog", () => {
  it("saves edited content into the chosen space", async () => {
    render(<SaveMemoryDialog open draft="原始回复" token="t" onOpenChange={() => {}} />);
    const box = await screen.findByLabelText("记忆内容");
    await userEvent.clear(box);
    await userEvent.type(box, "用户偏好中文回复");
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(createMemory).toHaveBeenCalled());
    expect(createMemory.mock.calls[0][2]).toMatchObject({ content: "用户偏好中文回复" });
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd webui && bun run test -- save-memory`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 最小实现**

`SaveMemoryDialog.tsx`：受控 Dialog，预填助手回复、可编辑 textarea（label「记忆内容」）、类型选择（fact/preference/rule/experience）、空间下拉（首项「默认空间」）、保存调用 `createMemory`，成功后显示回执（写入 id + 目标空间）并清空按钮 pending。`MessageBubble.tsx`：在 `data-assistant-footer` 里 `showFeedbackButtons` 分支后加 Brain 图标按钮，`aria-label` 为 `t("message.saveMemory")`，点击设置 state 打开对话框；`onOpenChange` 关闭。

- [ ] **Step 4: 运行确认通过**

Run: `cd webui && bun run test -- save-memory`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add webui/src/components/thread/SaveMemoryDialog.tsx webui/src/components/MessageBubble.tsx webui/src/tests/save-memory-dialog.test.tsx
git commit -m "feat(webui): save assistant reply as memory from message footer"
```

---

### Task 5: 回归验证

- [ ] **Step 1:** `pytest tests/memory tests/webui/test_memory_routes.py tests/webui/test_memory_spaces_api.py -q`
- [ ] **Step 2:** `cd webui && bun run test`
- [ ] **Step 3:** `ruff check nanobot/memory nanobot/webui` 与 `cd webui && bun run build`

Expected: 全部通过；若既有用例因页签默认值变化失败，修断言而不是放宽行为。

---

## Self-review

- 覆盖 spec 增量 1 的空间容器、空间菜单、手动保存；溢出转存在 spec §4，属独立计划。
- 没有 `space_id` 的旧行由默认空间回填，删除记忆不影响空间计数（计数实时 SQL）。
- 前端只读空间列表走 HTTP，写空间走已认证 WS，与现有 `memory.*` 写动作一致。
