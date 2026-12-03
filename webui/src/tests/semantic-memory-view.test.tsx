import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  fetchSemanticGraph: vi.fn(),
  fetchRelatedMemories: vi.fn(),
  recallSemanticMemories: vi.fn(),
  fetchSemanticEntities: vi.fn(),
}));

vi.mock("@/lib/api", () => api);
vi.mock("@/providers/ClientProvider", () => ({ useClient: () => ({ token: "token", client: {} }) }));
vi.mock("@/components/settings/memory/MemoryListView", () => ({ MemoryListView: () => <div>内容</div> }));
vi.mock("@/components/settings/memory/MemoryEditDialog", () => ({ MemoryEditDialog: () => null }));

import { SemanticMemoryView } from "@/components/settings/memory/SemanticMemoryView";

describe("SemanticMemoryView", () => {
  it("切换工作区后使用新范围检索并渲染结果", async () => {
    api.fetchSemanticGraph.mockResolvedValue({
      items: [],
      edges: [],
      total: 0,
      workspace_options: [{ id: "project-a", name: "项目 A" }, { id: "project-b", name: "项目 B" }],
    });
    api.recallSemanticMemories.mockResolvedValue({
      items: [{
        id: "memory-b",
        content: "项目 B 的部署约定",
        type: "rule",
        priority: "long_term",
        source: "manual",
        importance_score: 0.8,
        access_count: 0,
        tags: [],
        subject: "",
        predicate: "",
        confidence: 1,
        decay_rate: 0,
        expires_at: null,
        last_accessed_at: null,
        superseded_by: null,
        source_episode_id: null,
        scope: "global",
        workspace_id: "project-b",
        created_at: "2026-01-01",
        updated_at: "2026-01-01",
        metadata: {},
      }],
      total: 1,
      query: "部署",
      mode: "smart",
    });
    api.fetchSemanticEntities.mockResolvedValue({ entities: [], items: [] });
    api.fetchRelatedMemories.mockResolvedValue({ items: [], edges: [], total: 0 });
    render(<SemanticMemoryView />);

    const scope = await screen.findByLabelText("Memory workspace");
    fireEvent.click(scope);
    fireEvent.click(await screen.findByRole("option", { name: "项目 B" }));
    fireEvent.click(screen.getByRole("tab", { name: "Recall" }));
    fireEvent.change(screen.getByLabelText("Search semantic memory"), { target: { value: "部署" } });
    fireEvent.click(screen.getByRole("button", { name: "Recall" }));

    await waitFor(() => expect(api.recallSemanticMemories).toHaveBeenCalledWith(
      "token",
      "部署",
      expect.objectContaining({ workspace: "project-b" }),
    ));
    expect(await screen.findByText("项目 B 的部署约定")).toBeInTheDocument();
  });
});
