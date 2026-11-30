import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { SaveMemoryDialog } from "@/components/thread/SaveMemoryDialog";
import type { MemorySpacePayload } from "@/lib/types";

const client = { requestMutation: vi.fn() };
const api = vi.hoisted(() => ({
  listMemorySpaces: vi.fn(),
  createMemory: vi.fn(),
  createProjectDocument: vi.fn(),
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
  id: "space-1",
  workspace_id: "default",
  name: "项目空间",
  description: "",
  is_default: false,
  enabled: true,
  memory_count: 2,
  created_at: "2026-11-30T10:00:00",
  updated_at: "2026-11-30T10:00:00",
  ...over,
});

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("zh-CN");
  api.listMemorySpaces.mockResolvedValue({
    spaces: [space({ id: "space-default:default", name: "默认空间", is_default: true }), space()],
    default_space_id: "space-default:default",
  });
  api.createMemory.mockResolvedValue({
    memory: {
      id: "memory-1234567890",
      content: "记住这条",
      type: "fact",
      priority: "long_term",
      source: "manual",
      importance_score: 0.5,
      access_count: 0,
      tags: [],
      subject: "",
      predicate: "",
      confidence: 0.5,
      decay_rate: 0.1,
      expires_at: null,
      last_accessed_at: null,
      superseded_by: null,
      source_episode_id: null,
      scope: "global",
      workspace_id: "default",
      space_id: "space-1",
      created_at: "2026-11-30T10:00:00",
      updated_at: "2026-11-30T10:00:00",
      metadata: {},
    },
  });
});
afterEach(cleanup);

describe("保存为记忆对话框", () => {
  it("用助手回复预填候选内容，并可选择目标空间", async () => {
    render(<SaveMemoryDialog candidate="  用户偏好：改动前先说明边界。  " onClose={vi.fn()} />);
    const textarea = screen.getByLabelText("记忆内容") as HTMLTextAreaElement;
    expect(textarea.value).toBe("用户偏好：改动前先说明边界。");
    const target = screen.getByLabelText("保存到") as HTMLSelectElement;
    expect(target.value).toBe("space");
    expect(Array.from(target.options).map((option) => option.textContent)).toEqual([
      "热记忆",
      "记忆空间",
      "项目档案",
    ]);
    const spaceSelect = screen.getByLabelText("记忆空间") as HTMLSelectElement;
    await waitFor(() => expect(spaceSelect.value).toBe("space-default:default"));
    const options = Array.from(spaceSelect.options).map((option) => option.textContent);
    expect(options).toContain("项目空间 · 2");
  });

  it("保存后回执写明目标空间与记录号", async () => {
    const onClose = vi.fn();
    render(<SaveMemoryDialog candidate="记住这条" onClose={onClose} />);
    const select = screen.getByLabelText("记忆空间") as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe("space-default:default"));
    fireEvent.change(select, { target: { value: "space-1" } });
    fireEvent.change(screen.getByLabelText("记忆内容"), { target: { value: "记住这条" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(api.createMemory).toHaveBeenCalledWith(client, {
        content: "记住这条",
        type: "fact",
        space: "space-1",
      }),
    );
    const receipt = await screen.findByTestId("save-memory-receipt");
    expect(receipt).toHaveTextContent("项目空间");
    expect(receipt).toHaveTextContent("memory-1");
  });

  it("带上来源消息与回合，便于追溯", async () => {
    render(
      <SaveMemoryDialog
        candidate="记住这条"
        sourceMessageId="msg-1"
        sourceTurnId="turn-abcdefghijklmnopqrst"
        onClose={vi.fn()}
      />,
    );
    const spaceSelect = screen.getByLabelText("记忆空间") as HTMLSelectElement;
    await waitFor(() => expect(spaceSelect.value).toBe("space-default:default"));
    expect(screen.getByText("来源回合：turn-abcdefghijklm")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(api.createMemory).toHaveBeenCalledWith(client, {
        content: "记住这条",
        type: "fact",
        space: "space-default:default",
        metadata: {
          source_message_id: "msg-1",
          source_turn_id: "turn-abcdefghijklmnopqrst",
        },
      }),
    );
  });

  it("可改存为项目档案并校验标题", async () => {
    api.createProjectDocument.mockResolvedValue({
      document: { id: "doc-12345678", title: "部署记录" },
    });
    render(<SaveMemoryDialog candidate="记住这条" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByLabelText("记忆空间")).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("保存到"), { target: { value: "document" } });
    fireEvent.change(screen.getByLabelText("档案标题"), { target: { value: "部署记录" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(api.createProjectDocument).toHaveBeenCalledWith(client, {
        title: "部署记录",
        body: "记住这条",
      }),
    );
    expect(await screen.findByTestId("save-memory-receipt")).toHaveTextContent("部署记录");
  });

  it("保存中重复点击只提交一次", async () => {
    let resolveCreate!: (value: unknown) => void;
    api.createMemory.mockReturnValue(new Promise((resolve) => { resolveCreate = resolve; }));
    render(<SaveMemoryDialog candidate="记住这条" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByLabelText("记忆空间")).toBeInTheDocument());
    const button = screen.getByRole("button", { name: "保存" });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(api.createMemory).toHaveBeenCalledTimes(1);
    resolveCreate({
      memory: {
        id: "memory-1",
        content: "记住这条",
        space_id: "space-default:default",
      },
    });
  });

  it("保存失败时显示错误并保留内容", async () => {
    api.createMemory.mockRejectedValue(new Error("无法连接网关"));
    render(<SaveMemoryDialog candidate="记住这条" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByLabelText("保存到")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("无法连接网关");
    expect((screen.getByLabelText("记忆内容") as HTMLTextAreaElement).value).toBe("记住这条");
  });
});
