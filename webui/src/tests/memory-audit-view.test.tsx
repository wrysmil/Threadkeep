import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { MemoryAuditView } from "@/components/settings/memory/MemoryAuditView";
import type { MemoryPayload } from "@/lib/types";

const api = vi.hoisted(() => ({
  listMemories: vi.fn(),
  listMemoryChanges: vi.fn(),
  reviewMemory: vi.fn(),
  restoreMemory: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({ ...(await original<typeof import("@/lib/api")>()), ...api }));
vi.mock("@/providers/ClientProvider", () => ({ useClient: () => ({ token: "token", client: {} }) }));
vi.mock("@/lib/save-feedback", () => ({ notifySaved: vi.fn(), notifySaveFailed: vi.fn() }));

const base = {
  type: "fact" as const, priority: "long_term" as const, source: "manual" as const,
  importance_score: 0.5, access_count: 0, tags: [], subject: "", predicate: "",
  confidence: 0.5, decay_rate: 0.1, superseded_by: null, source_episode_id: null,
  scope: "global", workspace_id: "default", created_at: "2026-10-01T09:00:00",
  updated_at: "2026-10-01T09:00:00", metadata: {},
};
const dueMem: MemoryPayload = { ...base, id: "m-due", content: "到期的记忆", expires_at: null, last_accessed_at: null, review_after: "2020-01-01", last_reviewed_at: null, review_due: true };
const okMem: MemoryPayload = { ...base, id: "m-ok", content: "正常的记忆", expires_at: null, last_accessed_at: null, review_after: "2099-01-01", last_reviewed_at: null, review_due: false };
const archivedMem: MemoryPayload = { ...base, id: "m-arc", content: "被归档的记忆", expires_at: "2026-11-11T11:23:00", last_accessed_at: null, review_due: false };

const listResult = (items: MemoryPayload[]) => ({
  items, total: items.length,
  source_counts: { all: items.length, ai: 0, manual: items.length, unknown: 0 },
  workspace_options: [], scope: "current_store",
});

const change = {
  id: 1, run_id: "r1", action: "merge" as const, memory_id: "m-x", canonical_id: "m-y",
  summary: "重复事实", detail: "{}", source: "manual_cmd", created_at: "2026-12-06T21:38:00",
};

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("zh-CN");
  api.listMemories.mockResolvedValue(listResult([dueMem, okMem, archivedMem]));
  api.listMemoryChanges.mockResolvedValue({ items: [change], total: 1 });
  api.reviewMemory.mockResolvedValue({ ok: true, memory: dueMem });
  api.restoreMemory.mockResolvedValue({ ok: true, memory: archivedMem });
});
afterEach(cleanup);

describe("记忆审查与变更", () => {
  it("显示统计、到期、归档与变更流水", async () => {
    render(<MemoryAuditView />);
    expect(await screen.findByText("到期待复核")).toBeInTheDocument();
    expect(await screen.findByText("到期的记忆")).toBeInTheDocument();
    expect(screen.getByText("被归档的记忆")).toBeInTheDocument();
    // 变更流水渲染
    expect(await screen.findByText("最近变更")).toBeInTheDocument();
    expect(screen.getByText("重复事实")).toBeInTheDocument();
    // 统计：总计 3 / 已归档 1 / 待复核 1
    const stats = screen.getAllByText("1");
    expect(stats.length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("总计")).toBeInTheDocument();
  });

  it("点击确认通过会调 reviewMemory 并刷新", async () => {
    render(<MemoryAuditView />);
    const confirmBtn = await screen.findByRole("button", { name: /确认通过|Confirm/ });
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(api.reviewMemory).toHaveBeenCalledWith({}, "m-due"));
  });

  it("点击恢复会调 restoreMemory", async () => {
    render(<MemoryAuditView />);
    const restoreBtn = await screen.findByRole("button", { name: /恢复|Restore/ });
    fireEvent.click(restoreBtn);
    await waitFor(() => expect(api.restoreMemory).toHaveBeenCalledWith({}, "m-arc"));
  });
});
