import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  createMemory,
  deleteMemory,
  fetchMemory,
  fetchMemoryStats,
  fetchRelatedMemories,
  recallSemanticMemories,
  listMemories,
  restoreMemory,
  reviewMemory,
  searchMemories,
  updateMemory,
  type WebUIMutationTransport,
} from "@/lib/api";

const requestMutation = vi.fn();
const mutationTransport: WebUIMutationTransport = {
  requestMutation: <T>(
    action: string,
    payload?: Record<string, unknown>,
    timeoutMs?: number,
  ) => requestMutation(action, payload, timeoutMs) as Promise<T>,
};

describe("memory api helpers", () => {
  beforeEach(() => {
    requestMutation.mockReset();
    requestMutation.mockResolvedValue({});
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ items: [], query: "x" }),
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("lists memories with typed query params", async () => {
    await listMemories("tok", { type: "preference", order: "importance", limit: 5 });

    expect(fetch).toHaveBeenCalledWith(
      "/api/settings/memory/memories?type=preference&order=importance&limit=5",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
        credentials: "same-origin",
      }),
    );
  });

  it("omits query params that are left unset", async () => {
    await listMemories("tok");

    expect(fetch).toHaveBeenCalledWith(
      "/api/settings/memory/memories",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
      }),
    );
  });

  it("combines memory provenance, workspace, query and priority filters", async () => {
    await listMemories("tok", { origin: "manual", workspace: "ws-1", q: "边界", priority: "long_term", order: "updated" });
    const url = new URL(vi.mocked(fetch).mock.calls[0][0] as string, "http://localhost");
    expect(Object.fromEntries(url.searchParams)).toEqual({ origin: "manual", workspace: "ws-1", q: "边界", priority: "long_term", order: "updated" });
  });

  it("searches memories with q and type filters", async () => {
    await searchMemories("tok", "Python", { type: "fact", limit: 20 });

    expect(fetch).toHaveBeenCalledWith(
      "/api/settings/memory/memories/search?q=Python&type=fact&limit=20",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
      }),
    );
  });

  it("percent-encodes memory and related ids", async () => {
    await fetchMemory("tok", "mem+/=");
    expect(fetch).toHaveBeenCalledWith(
      "/api/settings/memory/memories/get?id=mem%2B%2F%3D",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
      }),
    );

    await fetchRelatedMemories("tok", "mem 1", { workspace: "ws-a" });
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/settings/memory/semantic/related?id=mem+1&workspace=ws-a",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
      }),
    );
  });

  it("submits workspace, mode and type when recalling", async () => {
    await recallSemanticMemories("tok", "结账 性能", {
      workspace: "ws-a", mode: "keyword", type: "fact", limit: 10,
    });
    const [path, init] = vi.mocked(fetch).mock.calls[0];
    const url = new URL(String(path), "http://localhost");
    expect(url.pathname).toBe("/api/settings/memory/semantic/recall");
    expect(Object.fromEntries(url.searchParams)).toEqual({
      q: "结账 性能", workspace: "ws-a", mode: "keyword", type: "fact", limit: "10",
    });
    expect(init?.headers).toEqual({ Authorization: "Bearer tok" });
  });

  it("fetches memory stats", async () => {
    await fetchMemoryStats("tok");
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/settings/memory/stats",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
      }),
    );
  });

  it("creates a memory over the WebSocket", async () => {
    await createMemory(mutationTransport, {
      content: "用户偏好繁体中文",
      type: "preference",
      priority: "long_term",
      importanceScore: 0.8,
      tags: ["中文"],
    });

    expect(requestMutation).toHaveBeenCalledWith(
      "memory.create",
      {
        content: "用户偏好繁体中文",
        type: "preference",
        priority: "long_term",
        importance_score: 0.8,
        tags: ["中文"],
      },
      20_000,
    );
    expect(fetch).not.toHaveBeenCalled();
  });

  it("omits unset memory fields from create/update payloads", async () => {
    await createMemory(mutationTransport, { content: "hello", type: "fact" });
    expect(requestMutation).toHaveBeenLastCalledWith(
      "memory.create",
      { content: "hello", type: "fact" },
      20_000,
    );

    await updateMemory(mutationTransport, "mem_1", { content: "updated" });
    expect(requestMutation).toHaveBeenLastCalledWith(
      "memory.update",
      { id: "mem_1", content: "updated" },
      20_000,
    );
  });

  it("passes the selected workspace through memory updates", async () => {
    const patch = { workspace: "default" };
    await updateMemory(mutationTransport, "mem_1", patch);

    expect(requestMutation).toHaveBeenCalledWith(
      "memory.update",
      { id: "mem_1", workspace: "default" },
      20_000,
    );
  });

  it("deletes memories over the WebSocket", async () => {
    await deleteMemory(mutationTransport, "mem_1");
    expect(requestMutation).toHaveBeenLastCalledWith("memory.delete", { id: "mem_1" }, 20_000);
  });

  it("reviews and restores memories over the WebSocket", async () => {
    await reviewMemory(mutationTransport, "mem_1");
    expect(requestMutation).toHaveBeenLastCalledWith("memory.review", { id: "mem_1" }, 20_000);

    await restoreMemory(mutationTransport, "mem_1");
    expect(requestMutation).toHaveBeenLastCalledWith("memory.restore", { id: "mem_1" }, 20_000);
  });
});
