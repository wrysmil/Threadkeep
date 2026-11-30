import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { SpaceMergePanel } from "@/components/settings/memory/SpaceMergePanel";
import type {
  MemoryMergePayload,
  MemoryMergeRunPayload,
  MemorySpacePayload,
} from "@/lib/types";

const client = { requestMutation: vi.fn() };
const api = vi.hoisted(() => ({
  mergeMemorySpaces: vi.fn(),
  listMemoryMergeRuns: vi.fn(),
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

const space = (id: string, name: string): MemorySpacePayload => ({
  id,
  workspace_id: "default",
  name,
  description: "",
  is_default: id === "space-default:default",
  enabled: true,
  memory_count: 2,
  created_at: "2026-11-30T10:00:00",
  updated_at: "2026-11-30T10:00:00",
});

const merge = (over: Partial<MemoryMergePayload> = {}): MemoryMergePayload => ({
  id: "",
  workspace_id: "default",
  source_space_id: "space-src",
  source_space_name: "项目空间",
  target_space_id: "space-default:default",
  target_space_name: "默认空间",
  dry_run: true,
  status: "applied",
  created_at: "2026-11-30T10:00:00",
  total: 3,
  created_count: 2,
  deduped_count: 1,
  items: [],
  ...over,
});

const run = (over: Partial<MemoryMergeRunPayload> = {}): MemoryMergeRunPayload => ({
  id: "spm-1",
  workspace_id: "default",
  source_space_id: "space-src",
  target_space_id: "space-default:default",
  status: "applied",
  totals: { total: 3, created: 2, deduped: 1 },
  created_at: "2026-11-30T10:00:00",
  reverted_at: null,
  ...over,
});

const spaces = [space("space-default:default", "默认空间"), space("space-src", "项目空间")];

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("zh-CN");
  api.listMemoryMergeRuns.mockResolvedValue({ runs: [] });
});
afterEach(cleanup);

describe("SpaceMergePanel", () => {
  it("预览显示可新增与跳过数量而不落库", async () => {
    api.mergeMemorySpaces.mockResolvedValue(merge());
    render(<SpaceMergePanel spaces={spaces} />);

    fireEvent.change(screen.getByLabelText("源空间"), { target: { value: "space-src" } });
    fireEvent.change(screen.getByLabelText("目标空间"), {
      target: { value: "space-default:default" },
    });
    fireEvent.click(screen.getByRole("button", { name: "预览" }));

    await waitFor(() => expect(api.mergeMemorySpaces).toHaveBeenCalled());
    expect(api.mergeMemorySpaces).toHaveBeenCalledWith(client, {
      source: "space-src",
      target: "space-default:default",
      dryRun: true,
    });
    expect(await screen.findByTestId("memory-merge-receipt")).toHaveTextContent(
      "可新增 2 条，跳过重复 1 条",
    );
  });

  it("执行合并后刷新历史", async () => {
    api.mergeMemorySpaces.mockImplementation(
      (_client: unknown, input: { dryRun: boolean }) =>
        Promise.resolve(
          input.dryRun ? merge({ dry_run: true }) : merge({ id: "spm-1", dry_run: false }),
        ),
    );
    const onMerged = vi.fn();
    render(<SpaceMergePanel spaces={spaces} onMerged={onMerged} />);

    fireEvent.change(screen.getByLabelText("源空间"), { target: { value: "space-src" } });
    fireEvent.change(screen.getByLabelText("目标空间"), {
      target: { value: "space-default:default" },
    });
    fireEvent.click(screen.getByRole("button", { name: "预览" }));
    await screen.findByTestId("memory-merge-receipt");
    api.listMemoryMergeRuns.mockResolvedValue({ runs: [run()] });
    fireEvent.click(screen.getByRole("button", { name: "执行合并" }));

    await waitFor(() => expect(onMerged).toHaveBeenCalled());
    expect(api.mergeMemorySpaces).toHaveBeenCalledWith(client, {
      source: "space-src",
      target: "space-default:default",
      dryRun: false,
    });
    expect(await screen.findByText("新增 2 · 跳过 1")).toBeInTheDocument();
  });

  it("撤销合并调用撤销接口", async () => {
    api.listMemoryMergeRuns.mockResolvedValue({ runs: [run()] });
    api.revertMemoryMerge.mockResolvedValue({
      id: "spm-1",
      status: "reverted",
      removed: 2,
      conflicts: 1,
    });
    render(<SpaceMergePanel spaces={spaces} />);

    fireEvent.click(await screen.findByRole("button", { name: "撤销合并" }));

    await waitFor(() => expect(api.revertMemoryMerge).toHaveBeenCalledWith(client, "spm-1"));
    expect(await screen.findByTestId("memory-merge-revert-receipt")).toHaveTextContent(
      "已撤销 2 条；1 条副本被修改过，已保留。",
    );
  });

  it("源空间与目标空间相同时禁用按钮", async () => {
    render(<SpaceMergePanel spaces={spaces} />);

    fireEvent.change(screen.getByLabelText("源空间"), { target: { value: "space-src" } });
    fireEvent.change(screen.getByLabelText("目标空间"), { target: { value: "space-src" } });

    expect(screen.getByRole("button", { name: "执行合并" })).toBeDisabled();
  });

  it("切换空间后清空预览，必须重新预览才能执行", async () => {
    api.mergeMemorySpaces.mockResolvedValue(merge());
    const extra = space("space-extra", "另一个空间");
    render(<SpaceMergePanel spaces={[...spaces, extra]} />);

    fireEvent.change(screen.getByLabelText("源空间"), { target: { value: "space-src" } });
    fireEvent.change(screen.getByLabelText("目标空间"), {
      target: { value: "space-default:default" },
    });
    fireEvent.click(screen.getByRole("button", { name: "预览" }));
    await screen.findByTestId("memory-merge-receipt");
    expect(screen.getByRole("button", { name: "执行合并" })).toBeEnabled();

    fireEvent.change(screen.getByLabelText("源空间"), { target: { value: "space-extra" } });
    expect(screen.queryByTestId("memory-merge-receipt")).toBeNull();
    expect(screen.getByRole("button", { name: "执行合并" })).toBeDisabled();
    expect(screen.getByText("请先预览当前源空间与目标空间，再执行合并。")).toBeInTheDocument();
  });

  it("停用空间不出现在合并选项中", () => {
    const disabled = { ...space("space-off", "停用空间"), enabled: false };
    render(<SpaceMergePanel spaces={[...spaces, disabled]} />);

    const options = Array.from(
      (screen.getByLabelText("源空间") as HTMLSelectElement).options,
    ).map((option) => option.textContent);
    expect(options).not.toContain("停用空间");
  });
});
