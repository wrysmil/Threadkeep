import { describe, expect, it } from "vitest";

import { buildMemoryReceipts, countWrittenReceipts } from "@/lib/memory-receipts";
import type { ToolProgressEvent, UIMessage } from "@/lib/types";

function message(toolEvents: ToolProgressEvent[]): UIMessage {
  return { id: "m1", role: "assistant", content: "", createdAt: 0, kind: "trace", toolEvents };
}

describe("buildMemoryReceipts", () => {
  it("aggregates structured receipts and dedupes by call id", () => {
    const items = buildMemoryReceipts([
      message([
        { phase: "start", call_id: "c1", name: "runtime_memory", arguments: {} },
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
      ]),
    ]);
    expect(items.map((item) => item.callId)).toEqual(["c1", "c2"]);
    expect(countWrittenReceipts(items)).toBe(1);
  });

  it("falls back to text parsing for legacy transcripts", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "end",
          call_id: "c3",
          name: "add_memory",
          arguments: { content: "用户偏好简洁" },
          result: "已记住（新增一条 preference 记忆），MEMORY.md / USER.md 已同步。",
        },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].status).toBe("written");
    expect(items[0].summary).toBe("用户偏好简洁");
  });

  it("marks failed calls and ignores non-memory tools", () => {
    const items = buildMemoryReceipts([
      message([
        { phase: "error", call_id: "c4", name: "runtime_memory", arguments: {}, error: "容量超限" },
        { phase: "end", call_id: "c5", name: "read_file", arguments: { path: "a.txt" }, result: "ok" },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].status).toBe("failed");
    expect(items[0].summary).toBe("容量超限");
  });

  it("maps legacy delete outcomes to skipped or failed text statuses", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "end",
          call_id: "c10",
          name: "memory_delete",
          arguments: { query: "香菜" },
          result: "没有找到与「香菜」匹配的有效记忆，未删除任何内容。",
        },
        {
          phase: "end",
          call_id: "c11",
          name: "memory_space_remember",
          arguments: { content: "不吃香菜" },
          result: "这条记忆此前被用户删除过，已按遗忘登记拒绝重新写入（suppressed）。",
        },
      ]),
    ]);
    expect(items.map((item) => item.status)).toEqual(["skipped", "skipped"]);
    expect(items[1].summary).toBe("不吃香菜");
  });

  it("never counts recall tools as write receipts", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "end",
          call_id: "r1",
          name: "memory_space_recall",
          arguments: { query: "launch date" },
          receipt: { layer: "semantic", action: "recall", status: "written", summary: "召回" },
        },
        { phase: "end", call_id: "r2", name: "memory_search", arguments: { query: "x" }, result: "ok" },
      ]),
    ]);
    expect(items).toHaveLength(0);
  });

  it("falls back to text when a structured receipt is invalid", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "end",
          call_id: "c6",
          name: "memory_space_remember",
          arguments: { content: "偏好简洁" },
          result: "已记住（新增一条 preference 记忆），MEMORY.md / USER.md 已同步。",
          receipt: { layer: "unknown", action: "add", status: "written", summary: "偏好简洁" },
        },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].layer).toBe("semantic");
    expect(items[0].status).toBe("written");
    expect(items[0].summary).toBe("偏好简洁");
  });

  it("falls back to legacy English success text when the structured receipt is invalid", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "end",
          call_id: "c7",
          name: "runtime_memory",
          arguments: { content: "x" },
          result: "Entry added.",
          receipt: { layer: "runtime", action: "add", status: "written", summary: "   " },
        },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].status).toBe("written");
    expect(items[0].summary).toBe("x");
  });

  it("keeps unknown legacy outcomes visible without inventing a status", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "end",
          call_id: "c12",
          name: "memory_space_remember",
          arguments: { content: "待确认" },
          result: "Operation completed.",
        },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].status).toBe("unknown");
    expect(items[0].summary).toBe("待确认");
  });

  it("keeps the last phase for a repeated call id", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "error",
          call_id: "c8",
          name: "memory_delete",
          arguments: { query: "x" },
          error: "网络中断",
        },
      ]),
      message([
        {
          phase: "end",
          call_id: "c8",
          name: "memory_delete",
          arguments: { query: "x" },
          result: "已删除 1 条记忆。MEMORY.md / USER.md 已同步更新。",
        },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].status).toBe("written");
  });

  it("truncates long summaries and ignores events without call ids", () => {
    const items = buildMemoryReceipts([
      message([
        {
          phase: "end",
          name: "runtime_memory",
          arguments: { content: "x".repeat(400) },
          receipt: { layer: "runtime", action: "add", status: "written", summary: "y".repeat(400) },
        },
        {
          phase: "end",
          call_id: "c9",
          name: "runtime_memory",
          arguments: { content: "z".repeat(400) },
          receipt: { layer: "runtime", action: "add", status: "written", summary: "y".repeat(400) },
        },
      ]),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].summary).toHaveLength(120);
  });
});
