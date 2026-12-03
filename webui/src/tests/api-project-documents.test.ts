import { beforeEach, describe, expect, it, vi } from "vitest";
import { archiveProjectDocument, createProjectDocument, deleteProjectDocument, fetchProjectDocument, listProjectDocuments, listProjectDocumentWorkspaces, updateProjectDocument } from "@/lib/api";

const requestMutation = vi.fn();
const transport = { requestMutation };
describe("project document api", () => {
  beforeEach(() => { requestMutation.mockReset(); requestMutation.mockResolvedValue({ ok: true, result: {} }); vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ items: [] }) })); });
  it("encodes scoped reads", async () => { await listProjectDocumentWorkspaces("tok"); await listProjectDocuments("tok", { workspaceId: "ws/a", status: "active", query: "中文" }); await fetchProjectDocument("tok", "ws/a", "doc/1"); expect(vi.mocked(fetch).mock.calls.map((c) => c[0])).toEqual(["/api/settings/memory/project-documents/workspaces", "/api/settings/memory/project-documents?workspaceId=ws%2Fa&status=active&query=%E4%B8%AD%E6%96%87", "/api/settings/memory/project-documents/detail?workspaceId=ws%2Fa&id=doc%2F1"]); });
  it("uses stable actions and versions for writes", async () => { await createProjectDocument(transport, { workspaceId: "ws", requestId: "r1", title: "T", content: "C" }); await updateProjectDocument(transport, { workspaceId: "ws", id: "d", requestId: "r2", expectedRevision: 2, content: "D" }); await archiveProjectDocument(transport, { workspaceId: "ws", id: "d", requestId: "r3", expectedRevision: 3 }); expect(requestMutation.mock.calls.map((c) => c[0])).toEqual(["memory.project_document_create", "memory.project_document_update", "memory.project_document_archive"]); expect(requestMutation.mock.calls[1][1]).toMatchObject({ workspaceId: "ws", id: "d", expectedRevision: 2 }); });
  it("preserves business errors from both transports", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({
      code: "CURSOR_STALE", error: "stale", details: { workspaceId: "ws" },
    }), { status: 409 }));
    await expect(listProjectDocuments("tok", { workspaceId: "ws" }))
      .rejects.toMatchObject({ status: 409, code: "CURSOR_STALE", details: { workspaceId: "ws" } });
    requestMutation.mockResolvedValueOnce({ ok: false, error: { code: "REVISION_CONFLICT", message: "changed" } });
    await expect(updateProjectDocument(transport, { workspaceId: "ws", id: "d", requestId: "r1", expectedRevision: 1, content: "D" }))
      .rejects.toMatchObject({ code: "REVISION_CONFLICT" });
  });
  it("sends a scoped, versioned delete with the provided request id", async () => {
    const input = { workspaceId: "ws", id: "d", requestId: "r1", expectedRevision: 2 };
    requestMutation.mockResolvedValueOnce({ ok: true, result: { outcome: "deleted", id: "d" } });
    await expect(deleteProjectDocument(transport, input)).resolves.toMatchObject({ outcome: "deleted", id: "d" });
    expect(requestMutation).toHaveBeenCalledWith("memory.project_document_delete", input, expect.any(Number));
  });
});
