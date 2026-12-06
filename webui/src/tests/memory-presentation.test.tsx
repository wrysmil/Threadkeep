import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { MemoryListView } from "@/components/settings/memory/MemoryListView";
import { MemoryPage } from "@/components/workspace/MemoryPage";
import type { MemoryPayload } from "@/lib/types";

const api = vi.hoisted(() => ({ listMemories: vi.fn(), fetchMemory: vi.fn(), deleteMemory: vi.fn(), restoreMemory: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), ...api }));
vi.mock("@/providers/ClientProvider", () => ({ useClient: () => ({ token: "token", client: {} }) }));

const workspace = { id: "ws-threadkeep", name: "Threadkeep", path: "D:/projects/Threadkeep" };
const memory: MemoryPayload = {
  id: "m1", content: "文件修改前先说明改动边界", type: "rule", priority: "long_term", source: "extraction",
  importance_score: 0.8, access_count: 3, tags: ["协作"], subject: "用户", predicate: "偏好", confidence: 0.9,
  decay_rate: 0.1, expires_at: null, last_accessed_at: null, superseded_by: null, source_episode_id: null,
  scope: "global", workspace_id: "default", created_at: "2026-10-27T09:05:00", updated_at: "2026-10-27T09:05:00", metadata: {},
  ...{ origin_kind: "ai", generation_method: "ai", trigger_mode: "unknown", trigger_reason: "idle", workspaces: [workspace] },
};
const result = <T,>(items: T[]) => ({ items, total: items.length, source_counts: { all: items.length, ai: items.length, manual: 0, unknown: 0 }, workspace_options: [workspace], scope: "current_store" });

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("zh-CN");
  api.listMemories.mockResolvedValue(result([memory]));
  api.fetchMemory.mockResolvedValue({ memory });
});
afterEach(cleanup);

describe("记忆页面信息与筛选", () => {
  it("显示记忆页标题并保留分类和筛选", async () => {
    const { container } = render(<MemoryPage />);
    expect(await screen.findByRole("tab", { name: "长期信息" })).toBeInTheDocument();
    expect(screen.getByText("关于你的记忆")).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "对话片段" })).toBeNull();
    // 记忆已固定常开：不再有关闭开关，改为状态标记。
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.getByTestId("memory-always-on")).toBeInTheDocument();
    // 默认页签是运行时记忆，长期信息的搜索框要在切到该页签后出现。
    fireEvent.click(screen.getByRole("tab", { name: "长期信息" }));
    fireEvent.click(await screen.findByRole("tab", { name: "检索" }));
    expect(await screen.findByLabelText("搜索语义记忆")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toBeInTheDocument();
    expect(container.querySelector(".assistant-page-header")).toBeNull();
    expect(container.querySelector("img[src='/illustrations/threadkeep-toolbox.webp']")).toBeNull();
  });
  it("常驻展示完整日期、来源、工作区、重要性与引用次数，并使用图标详情", async () => {
    render(<MemoryListView />);
    expect(await screen.findByText(memory.content)).toBeInTheDocument();
    expect(screen.getByText("2026-10-27 09:05")).toBeInTheDocument();
    expect(screen.getAllByText("Threadkeep").length).toBeGreaterThan(0);
    expect(screen.getByText("重要性 高 · 80%")).toHaveClass("text-amber-800");
    expect(screen.getByText("已引用 3 次")).toBeInTheDocument();
    const row = screen.getByText(memory.content).closest("li")!;
    expect(within(row).getByRole("button", { name: "查看详情" })).toHaveAttribute("title", "查看详情");
    fireEvent.click(within(row).getByRole("button", { name: "查看详情" }));
    expect(await screen.findByRole("dialog", { name: "记忆详情" })).toBeInTheDocument();
    expect(await screen.findByText("置信度")).toBeInTheDocument();
  });

  it("把手写区笔记标成「手写笔记」而不是来源未记录", async () => {
    api.listMemories.mockResolvedValue(
      result([
        {
          ...memory,
          id: "note",
          source: "core_note",
          content: "手写区里的一条笔记",
          ...{
            origin_kind: "manual",
            generation_method: "manual",
            trigger_mode: "manual",
            trigger_reason: "core_note",
            workspaces: [workspace],
          },
        },
      ]),
    );
    render(<MemoryListView />);
    expect(await screen.findByText("手写笔记")).toBeInTheDocument();
    expect(screen.queryByText("来源未记录")).toBeNull();
  });

  it("将来源、工作区、关键词一起提交，清空搜索后恢复当前筛选", async () => {
    render(<MemoryListView />);
    await screen.findByText(memory.content);
    fireEvent.click(screen.getByRole("button", { name: /手动触发/ }));
    fireEvent.click(screen.getByRole("combobox", { name: "工作区" }));
    fireEvent.click(screen.getByRole("option", { name: /Threadkeep/ }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "边界" } });
    await waitFor(() => expect(api.listMemories).toHaveBeenLastCalledWith("token", expect.objectContaining({ origin: "manual", workspace: workspace.id, q: "边界" })));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "" } });
    await waitFor(() => expect(api.listMemories).toHaveBeenLastCalledWith("token", expect.objectContaining({ origin: "manual", workspace: workspace.id, q: undefined })));
  });

  it("忽略旧列表响应，避免快速切换后覆盖最新来源筛选", async () => {
    let resolveOld!: (value: ReturnType<typeof result<MemoryPayload>>) => void;
    api.listMemories.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    render(<MemoryListView />);
    await waitFor(() => expect(api.listMemories).toHaveBeenCalledTimes(1));
    api.listMemories.mockResolvedValue(result([{ ...memory, content: "最新手动记录" }]));
    fireEvent.click(screen.getByRole("button", { name: /手动触发/ }));
    await screen.findByText("最新手动记录");
    await act(async () => { resolveOld(result([memory])); });
    expect(screen.queryByText(memory.content)).not.toBeInTheDocument();
  });

  it("内容列表支持按重要程度从高到低排序", async () => {
    render(<MemoryListView />);
    await screen.findByText(memory.content);
    fireEvent.click(screen.getByRole("combobox", { name: "排序" }));
    fireEvent.click(screen.getByRole("option", { name: "重要性 · 从高到低" }));
    await waitFor(() => expect(api.listMemories).toHaveBeenLastCalledWith("token", expect.objectContaining({ order: "importance" })));
  });

  it("把搜索、工作区和次级筛选集中在同一工具栏，保留独立来源入口", async () => {
    render(<MemoryListView />);
    await screen.findByText(memory.content);
    const toolbar = screen.getByRole("toolbar", { name: "记忆筛选" });
    expect(within(toolbar).getByRole("searchbox")).toBeInTheDocument();
    expect(within(toolbar).getByRole("combobox", { name: "工作区" })).toBeInTheDocument();
    expect(within(toolbar).getByRole("combobox", { name: "类型" })).toBeInTheDocument();
    expect(within(toolbar).getByRole("combobox", { name: "保留时长" })).toBeInTheDocument();
    expect(within(toolbar).getByRole("combobox", { name: "排序" })).toBeInTheDocument();
    expect(within(toolbar).getByRole("status")).toHaveTextContent("筛选后 1 条");
    expect(within(toolbar).queryByRole("button", { name: /手动触发/ })).toBeNull();
    expect(screen.queryByText("按当前记忆库中保存的工作区归属筛选。")).toBeNull();
  });

  it("展示记忆的来源会话，缺标题时降级显示会话 id，手动记忆不显示", async () => {
    api.listMemories.mockResolvedValue(result([
      { ...memory, id: "m-titled", session_id: "websocket:deploy-2026", session_title: "部署流程讨论" },
      { ...memory, id: "m-untitled", session_id: "websocket:deleted-session", session_title: null },
      { ...memory, id: "m-manual", session_id: null },
    ]));
    render(<MemoryListView />);
    expect(await screen.findByText("会话：部署流程讨论")).toBeInTheDocument();
    expect(screen.getByText("会话：websocket:deleted-")).toBeInTheDocument();
    expect(screen.queryByText("来源会话未记录")).toBeNull();
  });

  it("不再提供记忆开关，改为常开标记", async () => {
    render(<MemoryPage />);
    expect(await screen.findByTestId("memory-always-on")).toBeInTheDocument();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("过期记忆提供恢复入口，恢复后刷新列表", async () => {
    api.listMemories.mockResolvedValue(result([
      { ...memory, id: "m-expired", content: "旧接口地址已停用", expires_at: "2025-09-01T00:00:00" },
    ]));
    render(<MemoryListView />);
    const row = (await screen.findByText("旧接口地址已停用")).closest("li")!;
    expect(within(row).getByText("已过期")).toBeInTheDocument();
    api.restoreMemory.mockResolvedValue({ ok: true, memory });
    fireEvent.click(within(row).getByRole("button", { name: "恢复" }));
    await waitFor(() => expect(api.restoreMemory).toHaveBeenCalledWith({}, "m-expired"));
    await waitFor(() => expect(api.listMemories).toHaveBeenCalledTimes(2));
  });
});
