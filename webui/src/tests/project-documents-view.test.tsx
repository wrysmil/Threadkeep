import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProjectDocumentsView } from "@/components/settings/memory/ProjectDocumentsView";
import { ApiError, type ProjectDocumentDetail } from "@/lib/api";

const api = vi.hoisted(() => ({
  listProjectDocuments: vi.fn(), listProjectDocumentWorkspaces: vi.fn(),
  fetchProjectDocument: vi.fn(), createProjectDocument: vi.fn(),
  updateProjectDocument: vi.fn(), archiveProjectDocument: vi.fn(),
  deleteProjectDocument: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), ...api }));
vi.mock("@/providers/ClientProvider", () => ({
  useClient: () => ({ token: "tok", client: { requestMutation: vi.fn() } }),
}));

const first: ProjectDocumentDetail = {
  id: "d", workspaceId: "ws", title: "Guide", description: "Details", content: "# Guide body",
  status: "active", revision: 1, contentHash: "hash", sizeBytes: 12,
  createdAt: "2026-12-03T00:00:00Z", updatedAt: "2026-12-03T00:00:00Z", archivedAt: null,
};
const usage = { activeBytes: 12, activeLimitBytes: 10240, activeCount: 1, archivedCount: 0, activeCountLimit: 500, maxDocumentBytes: 256 * 1024 };
const page = (items: ProjectDocumentDetail[]) => ({ items, nextCursor: null, usage });

async function chooseProject(user: ReturnType<typeof userEvent.setup>, name = "Project A") {
  await user.click(screen.getByRole("combobox", { name: "Project" }));
  await user.click(await screen.findByRole("option", { name }));
}

describe("ProjectDocumentsView", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.listProjectDocumentWorkspaces.mockResolvedValue({ items: [
      { id: "ws", name: "Project A" }, { id: "other", name: "Project B" },
    ] });
    api.listProjectDocuments.mockImplementation((_, opts) => Promise.resolve(page(opts.workspaceId === "ws" ? [first] : [])));
    api.fetchProjectDocument.mockResolvedValue({ document: first });
  });

  it("creates, previews without media requests, and reads back the saved Markdown", async () => {
    const user = userEvent.setup();
    api.createProjectDocument.mockResolvedValue({ document: first, outcome: "created", usage });
    const { container } = render(<ProjectDocumentsView />);
    await chooseProject(user);
    await user.click(screen.getByRole("button", { name: "New document" }));
    await user.type(screen.getByLabelText("Title"), "Guide");
    await user.click(screen.getByRole("textbox", { name: "Source paths" }));
    await user.paste("docs/guide.md");
    await user.click(screen.getByRole("textbox", { name: "Markdown content" }));
    await user.paste("# Safe preview\n\n![remote picture](https://example.org/picture.png)\n\n[remote link](https://example.org)");
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByRole("heading", { name: "Safe preview" })).toBeInTheDocument();
    expect(container.ownerDocument.querySelector("article img, article a")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("heading", { name: "Guide body" })).toBeInTheDocument();
    expect(api.createProjectDocument.mock.calls[0][1]).toMatchObject({
      workspaceId: "ws", requestId: expect.any(String), sourcePaths: ["docs/guide.md"],
    });
  });

  it("ignores a delayed detail and list from the previous workspace", async () => {
    const user = userEvent.setup();
    let resolveDetail!: (value: { document: ProjectDocumentDetail }) => void;
    api.fetchProjectDocument.mockImplementationOnce(() => new Promise((resolve) => { resolveDetail = resolve; }));
    render(<ProjectDocumentsView />);
    await chooseProject(user);
    await user.click(await screen.findByRole("button", { name: /^Guide\b/ }));
    await user.click(screen.getByRole("combobox", { name: "Project" }));
    await user.click(await screen.findByRole("option", { name: "Project B" }));
    await screen.findByText("No documents in this project yet.");
    await act(async () => { resolveDetail({ document: first }); });
    expect(screen.queryByRole("heading", { name: "Guide body" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Guide\b/ })).not.toBeInTheDocument();
  });

  it("preserves the local draft and requires an explicit rebase after conflict", async () => {
    const user = userEvent.setup();
    api.fetchProjectDocument.mockResolvedValueOnce({ document: first })
      .mockResolvedValue({ document: { ...first, revision: 2, content: "Server version" } });
    api.updateProjectDocument.mockRejectedValueOnce(new ApiError(409, "changed", "REVISION_CONFLICT"))
      .mockResolvedValue({ document: { ...first, revision: 3 }, outcome: "updated", usage });
    render(<ProjectDocumentsView />);
    await chooseProject(user);
    await user.click(await screen.findByRole("button", { name: /^Guide\b/ }));
    await user.click(await screen.findByRole("button", { name: "Edit", exact: true }));
    const markdown = screen.getByRole("textbox", { name: "Markdown content" });
    await user.clear(markdown);
    await user.type(markdown, "My draft");
    await user.click(screen.getByRole("button", { name: "Save" }));
    const rebase = await screen.findByRole("button", { name: "Keep draft and edit from latest version" });
    expect(markdown).toHaveValue("My draft");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await user.click(rebase);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.updateProjectDocument.mock.calls[1][1]).toMatchObject({ expectedRevision: 2, content: "My draft" }));
  });

  it("clears a rejected draft after cancel and lets the user edit the current revision", async () => {
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    api.fetchProjectDocument.mockResolvedValueOnce({ document: first })
      .mockResolvedValue({ document: { ...first, revision: 2, content: "New body" } });
    api.updateProjectDocument.mockRejectedValue(new ApiError(409, "changed", "REVISION_CONFLICT"));
    render(<ProjectDocumentsView />);
    await chooseProject(user);
    await user.click(await screen.findByRole("button", { name: /^Guide\b/ }));
    await user.click(await screen.findByRole("button", { name: "Edit", exact: true }));
    await user.type(screen.getByRole("textbox", { name: "Markdown content" }), "draft");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("button", { name: "Keep draft and edit from latest version" });
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(await screen.findByRole("button", { name: "Edit", exact: true }));
    expect(screen.getByRole("textbox", { name: "Markdown content" })).toHaveValue("New body");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Keep draft and edit from latest version" })).toBeNull();
    confirm.mockRestore();
  });

  it("replays the original timed-out payload and separates a failed refresh", async () => {
    const user = userEvent.setup();
    api.createProjectDocument.mockRejectedValueOnce(new ApiError(504, "timeout"))
      .mockResolvedValue({ document: first, outcome: "created", usage });
    api.fetchProjectDocument.mockRejectedValue(new Error("offline"));
    render(<ProjectDocumentsView />);
    await chooseProject(user);
    await user.click(screen.getByRole("button", { name: "New document" }));
    await user.type(screen.getByLabelText("Title"), "Guide");
    await user.type(screen.getByRole("textbox", { name: "Markdown content" }), "Draft");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await user.click(await screen.findByRole("button", { name: "Check and retry" }));
    expect(await screen.findByText("Project document saved. Refresh failed.")).toBeInTheDocument();
    expect(api.createProjectDocument.mock.calls[1][1]).toEqual(api.createProjectDocument.mock.calls[0][1]);
    await user.click(screen.getByRole("button", { name: "Retry loading document" }));
    expect(api.createProjectDocument).toHaveBeenCalledTimes(2);
  });

  it("confirms archive and opens the read-only document on the archive filter", async () => {
    const user = userEvent.setup();
    const archived = { ...first, status: "archived" as const, revision: 2 };
    api.fetchProjectDocument.mockResolvedValueOnce({ document: first }).mockResolvedValue({ document: archived });
    api.archiveProjectDocument.mockResolvedValue({ document: archived, outcome: "archived", usage });
    render(<ProjectDocumentsView />);
    await chooseProject(user);
    await user.click(await screen.findByRole("button", { name: /^Guide\b/ }));
    await user.click(await screen.findByRole("button", { name: "Archive" }));
    const confirmation = screen.getByRole("alertdialog");
    expect(api.archiveProjectDocument).not.toHaveBeenCalled();
    await user.click(within(confirmation).getByRole("button", { name: "Archive" }));
    await screen.findByRole("button", { name: "Copy Markdown" });
    expect(screen.getByRole("button", { name: /Archived 0/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "Edit", exact: true })).not.toBeInTheDocument();
  });

  it("cancels deletion or deletes through the API and reloads the list after confirmation", async () => {
    const user = userEvent.setup();
    api.deleteProjectDocument.mockImplementationOnce(async () => {
      api.listProjectDocuments.mockResolvedValue(page([]));
      return { outcome: "deleted", id: "d", usage };
    });
    render(<ProjectDocumentsView />);
    await chooseProject(user);
    await user.click(await screen.findByRole("button", { name: /^Guide\b/ }));
    await user.click(await screen.findByRole("button", { name: "Delete", exact: true }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Cancel" }));
    expect(api.deleteProjectDocument).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Delete", exact: true }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete", exact: true }));
    await screen.findByText("Project document deleted.");
    await screen.findByText("No documents in this project yet.");
    expect(api.deleteProjectDocument).toHaveBeenCalledTimes(1);
    expect(api.deleteProjectDocument.mock.calls[0][1]).toMatchObject({ workspaceId: "ws", id: "d", expectedRevision: 1 });
    expect(screen.queryByRole("heading", { name: "Guide" })).toBeNull();
  });
});
