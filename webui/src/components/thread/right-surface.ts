import type { KnowledgeSourceHit } from "@/lib/knowledge-sources";

/** 右侧同一时间只展示一个面：工作台为基底，文件/知识库/工具依次压栈。 */
export type RightSurface =
  | { kind: "workbench" }
  | { kind: "tools" }
  | { kind: "file"; path: string }
  | { kind: "knowledge"; source: KnowledgeSourceHit; hits: KnowledgeSourceHit[] };

export const WORKBENCH_SURFACE: RightSurface = { kind: "workbench" };

function sameRightSurface(left: RightSurface, right: RightSurface): boolean {
  if (left.kind !== right.kind) return false;
  if (left.kind === "file" && right.kind === "file") return left.path === right.path;
  if (left.kind === "knowledge" && right.kind === "knowledge") {
    return left.source === right.source;
  }
  return true;
}

/** Push a surface unless the top already shows the same thing. */
export function pushRightSurface(
  stack: readonly RightSurface[],
  next: RightSurface,
): RightSurface[] {
  const base = stack.length > 0 ? stack : [WORKBENCH_SURFACE];
  const top = base[base.length - 1];
  if (sameRightSurface(top, next)) return [...base];
  return [...base, next];
}

/** Pop one surface; the workbench is the non-removable base slot. */
export function popRightSurface(stack: readonly RightSurface[]): RightSurface[] {
  if (stack.length <= 1) return [WORKBENCH_SURFACE];
  return stack.slice(0, -1);
}
