import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const listRuntimeMemory = vi.fn();
const upsertRuntimeMemory = vi.fn();
const deleteRuntimeMemory = vi.fn();

vi.mock("@/lib/api", () => ({
  listRuntimeMemory: (...args: unknown[]) => listRuntimeMemory(...args),
  upsertRuntimeMemory: (...args: unknown[]) => upsertRuntimeMemory(...args),
  deleteRuntimeMemory: (...args: unknown[]) => deleteRuntimeMemory(...args),
}));

vi.mock("@/providers/ClientProvider", () => ({
  useClient: () => ({ client: {}, token: "test-token" }),
}));

import { RuntimeMemoryView } from "@/components/settings/memory/RuntimeMemoryView";

const PROFILE = {
  id: "u1",
  target: "user" as const,
  content: "回复先给结论",
  importance: "normal" as const,
  workspace_id: "default",
  branches: [],
  created_at: "2026-12-02T00:00:00Z",
  updated_at: "2026-12-02T00:00:00Z",
};

const RULE = {
  id: "m1",
  target: "memory" as const,
  content: "文档一律用中文",
  importance: "critical" as const,
  workspace_id: "default",
  branches: ["main"],
  created_at: "2026-12-02T00:00:00Z",
  updated_at: "2026-12-02T00:00:00Z",
};

describe("RuntimeMemoryView", () => {
  beforeEach(() => {
    listRuntimeMemory.mockReset();
    upsertRuntimeMemory.mockReset();
    deleteRuntimeMemory.mockReset();
    listRuntimeMemory.mockImplementation((_token: string, target: string) =>
      Promise.resolve(
        target === "user"
          ? { items: [PROFILE], usage: { used: 18, limit: 4096 } }
          : {
              items: [RULE],
              usage: { used: 21, limit: 10240 },
              workspaces: [
                { id: "default", name: "默认工作区" },
                { id: "ws-a", name: "工作区 A" },
              ],
            },
      ),
    );
  });

  it("renders both summaries and the entries", async () => {
    render(<RuntimeMemoryView />);
    expect(await screen.findByText("回复先给结论")).toBeInTheDocument();
    expect(screen.getByText("文档一律用中文")).toBeInTheDocument();
    expect(screen.getByText(/4096/)).toBeInTheDocument();
    expect(screen.getByText(/10240/)).toBeInTheDocument();
    expect(screen.getByText("2 条记忆")).toBeInTheDocument();
  });

  it("marks the profile card as global", async () => {
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    expect(screen.getByText("全局")).toBeInTheDocument();
  });

  it("shows the branch field only for working memory", async () => {
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    await userEvent.click(screen.getByRole("button", { name: "新建" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("添加运行时记忆")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("保存到")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("重要性")).toBeInTheDocument();
    // 用户画像是全局的，没有分支概念，这一栏不出现。
    expect(within(dialog).queryByLabelText("适用分支")).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "添加" })).toBeDisabled();

    await userEvent.click(within(dialog).getByRole("combobox", { name: "保存到" }));
    await userEvent.click(within(dialog).getByRole("option", { name: "工作记忆" }));
    expect(within(dialog).getByLabelText("适用分支")).toBeInTheDocument();
  });

  it("shows where workspace rules went when a save frees capacity", async () => {
    upsertRuntimeMemory.mockResolvedValue({
      success: true,
      maintenance: {
        kind: "working_memory_archive",
        workspaceId: "ws-a",
        targetBytes: 7168,
        archived: [{ runtimeEntryId: "m1", memoryId: "long-1" }],
      },
    });
    render(<RuntimeMemoryView />);
    await screen.findByText("文档一律用中文");
    await userEvent.click(screen.getByRole("button", { name: "新建" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("combobox", { name: "保存到" }));
    await userEvent.click(within(dialog).getByRole("option", { name: "工作记忆" }));
    await userEvent.type(within(dialog).getByLabelText("新条目内容"), "覆盖率检查");
    await userEvent.click(within(dialog).getByRole("button", { name: "添加" }));

    expect(await screen.findByRole("status")).toHaveTextContent(
      "已将 1 条工作记忆移入同一工作区的记忆空间。",
    );
  });

  it("submits the draft with the chosen placement and refreshes both scopes", async () => {
    upsertRuntimeMemory.mockResolvedValue({ message: "Entry added.", entryCount: 1 });
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    await userEvent.click(screen.getByRole("button", { name: "新建" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("新条目内容"), "文档一律中文");
    await userEvent.click(within(dialog).getByRole("combobox", { name: "保存到" }));
    await userEvent.click(within(dialog).getByRole("option", { name: "工作记忆" }));
    await userEvent.type(within(dialog).getByLabelText("适用分支"), "main, dev");
    await userEvent.click(within(dialog).getByRole("button", { name: "添加" }));

    await waitFor(() =>
      expect(upsertRuntimeMemory).toHaveBeenCalledWith(
        expect.anything(),
        expect.objectContaining({
          act: "add",
          target: "memory",
          content: "文档一律中文",
          importance: "normal",
          branches: ["main", "dev"],
          // 工作记忆必须写进当前选中的项目，否则会落到默认范围、页面上看不到。
          workspace_id: "ws-a",
        }),
      ),
    );
    // 写入后两个归属都会重新拉取，保证顶部合计与卡片计数同步。
    await waitFor(() =>
      expect(
        listRuntimeMemory.mock.calls.filter(([token]) => token === "test-token").length,
      ).toBeGreaterThanOrEqual(4),
    );
  });

  it("keeps the dialog open and shows the error when the write is rejected", async () => {
    upsertRuntimeMemory.mockRejectedValue(new Error("运行时记忆未写入：capacity"));
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    await userEvent.click(screen.getByRole("button", { name: "新建" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("新条目内容"), "x");
    await userEvent.click(within(dialog).getByRole("button", { name: "添加" }));

    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent("capacity");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("hides the default workspace option and picks the first project", async () => {
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    const picker = screen.getByRole("combobox", { name: "查看工作区" });
    await userEvent.click(picker);
    expect(screen.queryByRole("option", { name: "默认工作区" })).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: "工作区 A" })).toBeInTheDocument();
    await waitFor(() =>
      expect(listRuntimeMemory).toHaveBeenCalledWith("test-token", "memory", "ws-a"),
    );
  });

  it("scopes working memory to the chosen workspace", async () => {
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    await userEvent.click(screen.getByRole("combobox", { name: "查看工作区" }));
    await userEvent.click(screen.getByRole("option", { name: "工作区 A" }));

    await waitFor(() =>
      expect(listRuntimeMemory).toHaveBeenCalledWith("test-token", "memory", "ws-a"),
    );
  });

  it("confirms the workspace switch", async () => {
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    await userEvent.click(screen.getByRole("combobox", { name: "查看工作区" }));
    await userEvent.click(screen.getByRole("option", { name: "工作区 A" }));

    expect(await screen.findByText("已切换到「工作区 A」的工作记忆")).toBeInTheDocument();
  });

  it("disables the workspace picker while showing the profile", async () => {
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    const tabs = screen.getByRole("tablist", { name: "运行时记忆范围" });
    await userEvent.click(within(tabs).getByRole("tab", { name: /用户画像/ }));

    expect(screen.getByLabelText("查看工作区")).toBeDisabled();
  });

  it("edits an entry through the same dialog", async () => {
    upsertRuntimeMemory.mockResolvedValue({ message: "Entry replaced.", entryCount: 3 });
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    await userEvent.click(screen.getByRole("button", { name: /编辑：回复先给结论/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("编辑运行时记忆")).toBeInTheDocument();
    const field = within(dialog).getByLabelText("新条目内容");
    expect(field).toHaveValue("回复先给结论");

    await userEvent.clear(field);
    await userEvent.type(field, "回复先给结论，再给理由");
    await userEvent.click(within(dialog).getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(upsertRuntimeMemory).toHaveBeenCalledWith(
        expect.anything(),
        expect.objectContaining({
          act: "replace",
          old_text: "回复先给结论",
          target: "user",
          content: "回复先给结论，再给理由",
        }),
      ),
    );
  });

  it("asks for confirmation before deleting", async () => {
    deleteRuntimeMemory.mockResolvedValue({ deleted: "u1" });
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    await userEvent.click(screen.getByRole("button", { name: /删除：回复先给结论/ }));
    const confirm = await screen.findByRole("alertdialog");
    expect(within(confirm).getByText("删除这条运行时记忆？")).toBeInTheDocument();
    expect(deleteRuntimeMemory).not.toHaveBeenCalled();

    await userEvent.click(within(confirm).getByRole("button", { name: "删除" }));
    await waitFor(() => expect(deleteRuntimeMemory).toHaveBeenCalledWith({}, "u1"));
  });

  it("filters to working memory when its tab is selected", async () => {
    render(<RuntimeMemoryView />);
    await screen.findByText("回复先给结论");

    const tabs = screen.getByRole("tablist", { name: "运行时记忆范围" });
    await userEvent.click(within(tabs).getByRole("tab", { name: /工作记忆/ }));

    await waitFor(() => {
      expect(screen.queryByText("回复先给结论")).not.toBeInTheDocument();
    });
    expect(screen.getByText("文档一律用中文")).toBeInTheDocument();
  });
});
