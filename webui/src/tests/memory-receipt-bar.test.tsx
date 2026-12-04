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
  it("counts only successful changes and expands labelled details in Chinese", async () => {
    await i18n.changeLanguage("zh-CN");
    render(<MemoryReceiptBar messages={[receiptMessage()]} />);

    const toggle = screen.getByRole("button");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle).toHaveTextContent("本回合记忆");
    expect(toggle).toHaveTextContent("变更 1");
    expect(toggle).toHaveTextContent("另有 1 条未变更");
    expect(toggle).toHaveTextContent("失败 1");
    expect(screen.queryByText("回复先给结论")).toBeNull();
    expect(screen.queryByRole("list")).toBeNull();

    fireEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("list")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByText("运行时记忆")).toBeInTheDocument();
    expect(screen.getByText("语义记忆")).toBeInTheDocument();
    expect(screen.getByText("项目文档")).toBeInTheDocument();
    expect(screen.getByText("新增")).toBeInTheDocument();
    expect(screen.getByText("已存在")).toBeInTheDocument();
    expect(screen.getByText("失败")).toBeInTheDocument();
    expect(screen.getByText("权限不足")).toHaveClass("text-destructive");
  });

  it("uses English copy when the locale is English", async () => {
    await i18n.changeLanguage("en");
    render(<MemoryReceiptBar messages={[receiptMessage()]} />);

    const toggle = screen.getByRole("button");
    expect(toggle).toHaveTextContent("Memory this turn");
    expect(toggle).toHaveTextContent("1 changed");
    expect(toggle).toHaveTextContent("1 unchanged");
    expect(toggle).toHaveTextContent("1 failed");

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
    expect(bar).toHaveTextContent("变更 1");
    expect(container.querySelector('[data-thread-display-unit] [data-testid="memory-receipt-bar"]')).toBe(bar);
  });

  it("labels delete receipts by action instead of calling them writes", async () => {
    await i18n.changeLanguage("zh-CN");
    render(<MemoryReceiptBar messages={[{
      id: "d1",
      role: "assistant",
      content: "",
      createdAt: 0,
      kind: "trace",
      toolEvents: [{
        phase: "end",
        call_id: "c9",
        name: "memory_delete",
        arguments: { query: "香菜" },
        receipt: {
          layer: "semantic",
          action: "remove",
          status: "written",
          summary: "香菜",
        },
      }],
    }]} />);

    const toggle = screen.getByRole("button");
    expect(toggle).toHaveTextContent("变更 1");
    fireEvent.click(toggle);
    expect(screen.getByText("删除")).toBeInTheDocument();
  });

  it("renders one receipt bar at the turn bottom across activity segments", async () => {
    await i18n.changeLanguage("zh-CN");
    const prompt: UIMessage = {
      id: "u2",
      role: "user",
      content: "记住并删除",
      createdAt: 0,
      turnId: "turn-2",
    };
    const first: UIMessage = {
      id: "t2",
      role: "tool",
      content: "runtime_memory()",
      createdAt: 1,
      turnId: "turn-2",
      turnPhase: "activity",
      activitySegmentId: "seg-1",
      toolEvents: [{
        phase: "end",
        call_id: "s1",
        name: "runtime_memory",
        arguments: { action: "add", target: "user", content: "回复先给结论" },
        receipt: {
          layer: "runtime",
          action: "add",
          status: "written",
          summary: "回复先给结论",
        },
      }],
    };
    const second: UIMessage = {
      id: "t3",
      role: "tool",
      content: "memory_delete()",
      createdAt: 2,
      turnId: "turn-2",
      turnPhase: "activity",
      activitySegmentId: "seg-2",
      toolEvents: [{
        phase: "end",
        call_id: "s2",
        name: "memory_delete",
        arguments: { query: "旧偏好" },
        receipt: {
          layer: "semantic",
          action: "remove",
          status: "written",
          summary: "旧偏好",
        },
      }],
    };
    const answer: UIMessage = {
      id: "a2",
      role: "assistant",
      content: "已处理",
      createdAt: 3,
      turnId: "turn-2",
    };

    render(
      <ThreadMessages
        messages={[prompt, first, second, answer]}
        isStreaming={false}
      />,
    );

    const bars = screen.getAllByTestId("memory-receipt-bar");
    expect(bars).toHaveLength(1);
    expect(bars[0]).toHaveTextContent("变更 2");
    const unit = bars[0].closest("[data-thread-display-unit]");
    expect(unit).toHaveTextContent("已处理");
  });
});
