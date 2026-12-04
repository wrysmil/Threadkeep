import type { MemoryReceipt, ToolProgressEvent, UIMessage } from "@/lib/types";

export interface MemoryReceiptItem extends MemoryReceipt {
  callId: string;
  tool: string;
}

const SUMMARY_LIMIT = 120;

const MEMORY_WRITE_TOOLS = new Set([
  "runtime_memory",
  "add_memory",
  "memory_space_remember",
  "memory_delete",
  "memory_space_forget",
  "document_create",
  "document_manage",
]);

const LAYERS = new Set<string>(["runtime", "semantic", "document"]);
const STATUSES = new Set<string>(["written", "unchanged", "skipped", "failed"]);

function layerForTool(tool: string): MemoryReceipt["layer"] {
  if (tool.startsWith("document_")) return "document";
  if (tool === "runtime_memory") return "runtime";
  return "semantic";
}

function structuredReceipt(event: ToolProgressEvent): MemoryReceipt | null {
  const receipt: unknown = event.receipt;
  if (!receipt || typeof receipt !== "object") return null;
  const candidate = receipt as Partial<MemoryReceipt>;
  if (!LAYERS.has(candidate.layer as string)) return null;
  if (!STATUSES.has(candidate.status as string)) return null;
  if (typeof candidate.summary !== "string" || !candidate.summary.trim()) return null;
  const action =
    typeof candidate.action === "string" && candidate.action.trim() ? candidate.action : "write";
  return {
    ...candidate,
    action,
    summary: candidate.summary.trim().slice(0, SUMMARY_LIMIT),
  } as MemoryReceipt;
}

function fallbackReceipt(event: ToolProgressEvent, tool: string): MemoryReceipt | null {
  const layer = layerForTool(tool);
  if (event.phase === "error") {
    const message = typeof event.error === "string" && event.error.trim() ? event.error : "写入失败";
    return {
      layer,
      action: "write",
      status: "failed",
      summary: message.trim().slice(0, SUMMARY_LIMIT),
    };
  }
  if (event.phase !== "end") return null;

  const text = typeof event.result === "string" ? event.result : "";
  const args = (event.arguments ?? {}) as Record<string, unknown>;
  const summary =
    typeof args.content === "string" && args.content.trim()
      ? args.content.trim().slice(0, SUMMARY_LIMIT)
      : text.trim().slice(0, SUMMARY_LIMIT);
  const status = /已记住|已删除|已遗忘/.test(text)
    ? "written"
    : /未删除任何内容|没有找到与/.test(text)
      ? "skipped"
      : /已经在记忆库里|重复/.test(text)
        ? "unchanged"
        : /未写入|拒绝|失败/.test(text)
          ? "failed"
          : null;
  if (!status || !summary) return null;
  return { layer, action: "write", status, summary };
}

export function buildMemoryReceipts(messages: UIMessage[]): MemoryReceiptItem[] {
  const byCall = new Map<string, MemoryReceiptItem>();
  for (const message of messages) {
    for (const event of message.toolEvents ?? []) {
      const tool = event.name ?? "";
      const callId = event.call_id ?? "";
      if (!callId || !MEMORY_WRITE_TOOLS.has(tool)) continue;
      if (event.phase !== "end" && event.phase !== "error") continue;
      const receipt = structuredReceipt(event) ?? fallbackReceipt(event, tool);
      if (!receipt) continue;
      byCall.set(callId, { ...receipt, callId, tool });
    }
  }
  return [...byCall.values()];
}

export function countWrittenReceipts(items: MemoryReceiptItem[]): number {
  return items.filter((item) => item.status === "written").length;
}
