import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { DocumentsPanel } from "@/components/settings/memory/DocumentsPanel";
import { EvolutionPanel } from "@/components/settings/memory/EvolutionPanel";
import type { ProjectDocumentPayload, ReviewSuggestionPayload } from "@/lib/types";

const client = { requestMutation: vi.fn() };
const api = vi.hoisted(() => ({
  listProjectDocuments: vi.fn(),
  fetchProjectDocument: vi.fn(),
  createProjectDocument: vi.fn(),
  updateProjectDocument: vi.fn(),
  archiveProjectDocument: vi.fn(),
  restoreProjectDocument: vi.fn(),
  exportProjectDocument: vi.fn(),
  listReviewSuggestions: vi.fn(),
  runMemoryReview: vi.fn(),
  acceptReviewSuggestion: vi.fn(),
  rejectReviewSuggestion: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  ...api,
}));
vi.mock("@/lib/save-feedback", () => ({ notifySaved: vi.fn(), notifySaveFailed: vi.fn() }));
vi.mock("@/providers/ClientProvider", () => ({
  useClient: () => ({ token: "token", client }),
}));

const document = (over: Partial<ProjectDocumentPayload> = {}): ProjectDocumentPayload => ({
  id: "doc-1",
  workspace_id: "default",
  title: "记忆空间设计",
  summary: "分层与预算",
  body: "正文",
  status: "active",
  version: 2,
  space_id: "",
  tags: [],
  source_session_id: "",
  source_turn_id: "",
  created_at: "2026-11-30T10:00:00",
  updated_at: "2026-11-30T10:00:00",
  archived_at: "",
  ...over,
});

const suggestion = (over: Partial<ReviewSuggestionPayload> = {}): ReviewSuggestionPayload => ({
  id: "sug-1",
  workspace_id: "default",
  review_kind: "memory",
  session_id: "s1",
  turn_id: "t1",
  target_kind: "hot_memory",
  target_document_id: "",
  title: "记忆建议",
  content: "长期规则：提交前跑测试",
  rationale: "用户纠正过两次",
  confidence: 0.65,
  status: "pending",
  evidence: {},
  source_turn_ids: [],
  model: "",
  created_at: "2026-11-30T10:00:00",
  reviewed_at: "",
  applied_memory_id: "",
  applied_document_id: "",
  ...over,
});

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("zh-CN");
  api.listProjectDocuments.mockResolvedValue({ documents: [document()] });
  api.listReviewSuggestions.mockResolvedValue({ suggestions: [suggestion()] });
});
afterEach(cleanup);

describe("项目档案页签", () => {
  it("列出档案并显示版本与摘要", async () => {
    render(<DocumentsPanel />);
    expect(await screen.findByText("记忆空间设计")).toBeInTheDocument();
    expect(screen.getByText("v2")).toBeInTheDocument();
    expect(screen.getByText("分层与预算")).toBeInTheDocument();
  });

  it("创建档案后重新加载", async () => {
    api.createProjectDocument.mockResolvedValue({ document: document({ id: "doc-2" }) });
    render(<DocumentsPanel />);
    await screen.findByText("记忆空间设计");
    fireEvent.change(screen.getByLabelText("档案标题"), {
      target: { value: "新的档案" },
    });
    fireEvent.click(screen.getByRole("button", { name: "创建档案" }));
    await waitFor(() =>
      expect(api.createProjectDocument).toHaveBeenCalledWith(client, {
        title: "新的档案",
        summary: "",
        body: "",
      }),
    );
    await waitFor(() => expect(api.listProjectDocuments).toHaveBeenCalledTimes(2));
  });

  it("归档时带上当前版本", async () => {
    api.archiveProjectDocument.mockResolvedValue({
      document: document({ status: "archived", version: 3 }),
    });
    render(<DocumentsPanel />);
    await screen.findByText("记忆空间设计");
    fireEvent.click(screen.getByRole("button", { name: "归档档案" }));
    await waitFor(() =>
      expect(api.archiveProjectDocument).toHaveBeenCalledWith(client, "doc-1", 2),
    );
  });

  it("保存编辑走乐观版本校验，并用后端版本记录刷新历史", async () => {
    const version2 = { id: "v2", document_id: "doc-1", version: 2, title: "记忆空间设计", summary: "", body: "正文", author: "manual", note: "编辑", created_at: "2026-11-30T10:00:00" };
    const version3 = { ...version2, id: "v3", version: 3, body: "新正文", created_at: "2026-11-30T11:00:00" };
    api.fetchProjectDocument
      .mockResolvedValueOnce({ document: document(), versions: [version2] })
      .mockResolvedValueOnce({
        document: document({ version: 3, body: "新正文" }),
        versions: [version3, version2],
      });
    api.updateProjectDocument.mockResolvedValue({ document: document({ version: 3 }) });
    render(<DocumentsPanel />);
    fireEvent.click(await screen.findByText("记忆空间设计"));
    await screen.findByTestId("document-editor");
    fireEvent.click(screen.getByRole("button", { name: "保存为新版本" }));
    await waitFor(() =>
      expect(api.updateProjectDocument).toHaveBeenCalledWith(client, "doc-1", {
        expected_version: 2,
        title: "记忆空间设计",
        summary: "分层与预算",
        body: "正文",
      }),
    );
    await waitFor(() => expect(api.fetchProjectDocument).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("v3")).toBeInTheDocument();
    expect(screen.getByTestId("document-version-list")).toHaveTextContent("新正文");
  });

  it("搜索防抖后再请求，并可叠加状态筛选", async () => {
    render(<DocumentsPanel />);
    await screen.findByText("记忆空间设计");
    expect(api.listProjectDocuments).toHaveBeenCalledTimes(1);

    fireEvent.change(screen.getByLabelText("搜索档案"), { target: { value: "预算" } });
    expect(api.listProjectDocuments).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(api.listProjectDocuments).toHaveBeenLastCalledWith("token", {
        q: "预算",
        status: undefined,
      }),
    );

    fireEvent.change(screen.getByLabelText("档案状态"), { target: { value: "archived" } });
    await waitFor(() =>
      expect(api.listProjectDocuments).toHaveBeenLastCalledWith("token", {
        q: "预算",
        status: "archived",
      }),
    );
  });

  it("展示来源会话与回合，并可导出 Markdown", async () => {
    api.fetchProjectDocument.mockResolvedValue({
      document: document({ source_session_id: "sess-1", source_turn_id: "turn-1" }),
      versions: [],
    });
    api.exportProjectDocument.mockResolvedValue({ markdown: "# 记忆空间设计\n\n正文" });
    render(<DocumentsPanel />);
    fireEvent.click(await screen.findByText("记忆空间设计"));
    await screen.findByTestId("document-editor");

    expect(screen.getByTestId("document-source")).toHaveTextContent("sess-1");
    expect(screen.getByTestId("document-source")).toHaveTextContent("turn-1");

    fireEvent.click(screen.getByRole("button", { name: "导出 Markdown" }));
    await waitFor(() =>
      expect(api.exportProjectDocument).toHaveBeenCalledWith("token", "doc-1"),
    );
    expect(await screen.findByTestId("document-export-receipt")).toHaveTextContent(
      "# 记忆空间设计",
    );
  });
});

describe("自进化页签", () => {
  it("列出待审阅建议与置信度", async () => {
    render(<EvolutionPanel />);
    expect(await screen.findByText("记忆建议")).toBeInTheDocument();
    expect(screen.getByText("热记忆")).toBeInTheDocument();
    expect(screen.getByText("置信度 0.65")).toBeInTheDocument();
  });

  it("生成建议时把多行证据拆成数组", async () => {
    api.runMemoryReview.mockResolvedValue({ created: [], count: 0 });
    render(<EvolutionPanel />);
    await screen.findByText("记忆建议");
    fireEvent.change(screen.getByLabelText("本轮纠正"), {
      target: { value: "先读文件\n不要自动改技能" },
    });
    fireEvent.click(screen.getByRole("button", { name: "生成建议" }));
    await waitFor(() =>
      expect(api.runMemoryReview).toHaveBeenCalledWith(client, {
        evidence: { decisions: [], corrections: ["先读文件", "不要自动改技能"] },
      }),
    );
  });

  it("采纳后重新加载列表", async () => {
    api.acceptReviewSuggestion.mockResolvedValue({
      suggestion: suggestion({ status: "accepted" }),
      memory_id: "mem-1",
      document_id: "",
    });
    render(<EvolutionPanel />);
    await screen.findByText("记忆建议");
    fireEvent.click(screen.getByRole("button", { name: "采纳建议" }));
    await waitFor(() => expect(api.acceptReviewSuggestion).toHaveBeenCalledWith(client, "sug-1"));
    await waitFor(() => expect(api.listReviewSuggestions).toHaveBeenCalledTimes(2));
  });

  it("拒绝后重新加载列表", async () => {
    api.rejectReviewSuggestion.mockResolvedValue({ suggestion_id: "sug-1", status: "rejected" });
    render(<EvolutionPanel />);
    await screen.findByText("记忆建议");
    fireEvent.click(screen.getByRole("button", { name: "拒绝建议" }));
    await waitFor(() => expect(api.rejectReviewSuggestion).toHaveBeenCalledWith(client, "sug-1", ""));
  });
});
