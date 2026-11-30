import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { MemorySpacesPanel } from "@/components/settings/memory/MemorySpacesPanel";
import type { MemorySpacePayload } from "@/lib/types";

const client = { requestMutation: vi.fn() };
const api = vi.hoisted(() => ({
  listMemorySpaces: vi.fn(),
  createMemorySpace: vi.fn(),
  updateMemorySpace: vi.fn(),
  transferMemoryOverflow: vi.fn(),
  listMemoryMergeRuns: vi.fn(),
  mergeMemorySpaces: vi.fn(),
  revertMemoryMerge: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  ...api,
}));
vi.mock("@/lib/save-feedback", () => ({ notifySaved: vi.fn(), notifySaveFailed: vi.fn() }));
vi.mock("@/providers/ClientProvider", () => ({
  useClient: () => ({ token: "token", client }),
}));

const space = (over: Partial<MemorySpacePayload> = {}): MemorySpacePayload => ({
  id: "space-default:default",
  workspace_id: "default",
  name: "默认空间",
  description: "未指定空间的记忆默认归入这里",
  is_default: true,
  enabled: true,
  memory_count: 3,
  created_at: "2026-11-30T10:00:00",
  updated_at: "2026-11-30T10:00:00",
  ...over,
});

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("zh-CN");
  api.listMemoryMergeRuns.mockResolvedValue({ runs: [] });
  api.listMemorySpaces.mockResolvedValue({
    spaces: [space()],
    default_space_id: "space-default:default",
  });
});
afterEach(cleanup);

describe("记忆空间页签", () => {
  it("列出空间、标记默认空间并显示记忆条数", async () => {
    render(<MemorySpacesPanel />);
    expect((await screen.findAllByText("默认空间")).length).toBeGreaterThan(0);
    expect(screen.getByText("默认")).toBeInTheDocument();
    expect(screen.getByText("3 条记忆")).toBeInTheDocument();
    expect(screen.getByText("未指定空间的记忆默认归入这里")).toBeInTheDocument();
  });

  it("创建空间后重新加载列表", async () => {
    api.createMemorySpace.mockResolvedValue({
      space: space({ id: "space-1", name: "项目复盘", is_default: false, memory_count: 0 }),
    });
    api.listMemorySpaces
      .mockResolvedValueOnce({ spaces: [space()], default_space_id: "space-default:default" })
      .mockResolvedValueOnce({
        spaces: [space(), space({ id: "space-1", name: "项目复盘", is_default: false, memory_count: 0 })],
        default_space_id: "space-default:default",
      });

    render(<MemorySpacesPanel />);
    await screen.findAllByText("默认空间");
    fireEvent.change(screen.getByLabelText("空间名称"), { target: { value: "项目复盘" } });
    fireEvent.click(screen.getByRole("button", { name: "创建空间" }));

    await waitFor(() => expect(api.createMemorySpace).toHaveBeenCalledWith(client, { name: "项目复盘" }));
    expect((await screen.findAllByText("项目复盘")).length).toBeGreaterThan(0);
    expect(api.listMemorySpaces).toHaveBeenCalledTimes(2);
  });

  it("重命名空间走更新接口", async () => {
    api.updateMemorySpace.mockResolvedValue({ space: space({ name: "长期记忆" }) });
    render(<MemorySpacesPanel />);
    await screen.findAllByText("默认空间");
    fireEvent.click(screen.getByRole("button", { name: "重命名空间" }));
    const input = screen.getByLabelText("重命名空间");
    fireEvent.change(input, { target: { value: "长期记忆" } });
    fireEvent.click(screen.getByRole("button", { name: "确认重命名" }));

    await waitFor(() =>
      expect(api.updateMemorySpace).toHaveBeenCalledWith(client, "space-default:default", {
        name: "长期记忆",
      }),
    );
    expect((await screen.findAllByText("长期记忆")).length).toBeGreaterThan(0);
  });

  it("默认空间不允许停用", async () => {
    render(<MemorySpacesPanel />);
    await screen.findAllByText("默认空间");
    expect(screen.getByRole("button", { name: "停用空间" })).toBeDisabled();
  });
});


describe("整理热记忆", () => {
  it("把溢出条目转进默认空间并给出回执", async () => {
    api.transferMemoryOverflow.mockResolvedValue({
      status: "ok",
      workspace_id: "default",
      space_id: "space-default:default",
      space_name: "默认空间",
      budget_chars: 1500,
      receipts: [
        {
          memory_id: "m1",
          space_id: "space-default:default",
          space_name: "默认空间",
          index_state: "pending",
        },
        {
          memory_id: "m2",
          space_id: "space-default:default",
          space_name: "默认空间",
          index_state: "pending",
        },
      ],
    });
    render(<MemorySpacesPanel />);
    await screen.findAllByText("默认空间");

    fireEvent.click(screen.getByRole("button", { name: "立即整理" }));

    const receipt = await screen.findByTestId("memory-overflow-receipt");
    expect(receipt).toHaveTextContent("已把 2 条记忆转入「默认空间」。");
    expect(api.transferMemoryOverflow).toHaveBeenCalledWith(client);
    await waitFor(() => expect(api.listMemorySpaces).toHaveBeenCalledTimes(2));
  });

  it("没有溢出时说明无需整理", async () => {
    api.transferMemoryOverflow.mockResolvedValue({
      status: "noop",
      workspace_id: "default",
      space_id: "space-default:default",
      space_name: "默认空间",
      budget_chars: 1500,
      receipts: [],
    });
    render(<MemorySpacesPanel />);
    await screen.findAllByText("默认空间");

    fireEvent.click(screen.getByRole("button", { name: "立即整理" }));

    const receipt = await screen.findByTestId("memory-overflow-receipt");
    expect(receipt).toHaveTextContent("热记忆没有超出预算，无需整理。");
    expect(api.listMemorySpaces).toHaveBeenCalledTimes(1);
  });
});
