import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { MemoryReceiptBar } from "@/components/thread/MemoryReceiptBar";
import { ThreadMessages } from "@/components/thread/ThreadMessages";
import type { UIMessage } from "@/lib/types";
import i18n from "@/i18n";

function receiptMessage(): UIMessage {
  return {
    id: "m1",
    role: "assistant",
    content: "",
    createdAt: 0,
    kind: "trace",
    toolEvents: [
      {
        phase: "end",
        call_id: "c1",
        name: "runtime_memory",
        arguments: { action: "add", target: "user", content: "回复先给结论" },
        receipt: { layer: "runtime", action: "add", status: "written", summary: "回复先给结论" },
      },
      {
        phase: "end",
        call_id: "c2",
        name: "memory_space_remember",
        arguments: { content: "偏好简洁" },
        receipt: { layer: "semantic", action: "add", status: "unchanged", summary: "偏好简洁" },
      },
      {
        phase: "error",
        call_id: "c3",
        name: "document_manage",
        error: "权限不足",
        receipt: { layer: "document", action: "write", status: "failed", summary: "权限不足" },
      },
    ],
  };
}

afterEach(async () => {
  cleanup();
  await act(async () => {
    await i18n.changeLanguage("en");
  });
});

describe("MemoryReceiptBar", () => {
  it("counts only written receipts and expands labelled details in Chinese", async () => {
    await i18n.changeLanguage("zh-CN");
    render(<MemoryReceiptBar messages={[receiptMessage()]} />);

    const toggle = screen.getByRole("button");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle).toHaveTextContent("本回合记忆");
    expect(toggle).toHaveTextContent("写入 1");
    expect(toggle).toHaveTextContent("另有 2 条未写入");
    expect(screen.queryByText("回复先给结论")).toBeNull();
    expect(screen.queryByRole("list")).toBeNull();

    fireEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("list")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByText("运行时记忆")).toBeInTheDocument();
    expect(screen.getByText("语义记忆")).toBeInTheDocument();
    expect(screen.getByText("项目文档")).toBeInTheDocument();
    expect(screen.getByText("已写入")).toBeInTheDocument();
    expect(screen.getByText("已存在")).toBeInTheDocument();
    expect(screen.getByText("失败")).toBeInTheDocument();
    expect(screen.getByText("权限不足")).toHaveClass("text-destructive");
  });

  it("uses English copy when the locale is English", async () => {
    await i18n.changeLanguage("en");
    render(<MemoryReceiptBar messages={[receiptMessage()]} />);

    const toggle = screen.getByRole("button");
    expect(toggle).toHaveTextContent("Memory this turn");
    expect(toggle).toHaveTextContent("1 written");
    expect(toggle).toHaveTextContent("2 not written");

    fireEvent.click(toggle);
    expect(screen.getByText("Runtime memory")).toBeInTheDocument();
    expect(screen.getByText("Already saved")).toBeInTheDocument();
  });

  it("renders nothing without memory receipts", () => {
    render(
      <MemoryReceiptBar
        messages={[{ id: "m2", role: "assistant", content: "", createdAt: 0 }]}
      />,
    );
    expect(screen.queryByTestId("memory-receipt-bar")).toBeNull();
  });

  it("renders below the turn activity inside ThreadMessages", async () => {
    await i18n.changeLanguage("zh-CN");
    const prompt: UIMessage = {
      id: "u1",
      role: "user",
      content: "记住我的偏好",
      createdAt: 0,
      turnId: "turn-1",
    };
    const trace: UIMessage = {
      ...receiptMessage(),
      id: "t1",
      role: "tool",
      content: "runtime_memory()",
      turnId: "turn-1",
      turnPhase: "activity",
    };
    const { container } = render(
      <ThreadMessages messages={[prompt, trace]} isStreaming={false} />,
    );

    const bar = screen.getByTestId("memory-receipt-bar");
    expect(bar).toHaveTextContent("本回合记忆");
    expect(bar).toHaveTextContent("写入 1");
    expect(container.querySelector('[data-thread-display-unit] [data-testid="memory-receipt-bar"]')).toBe(bar);
  });
});
