import { describe, expect, it } from "vitest";

import {
  WORKBENCH_SURFACE,
  popRightSurface,
  pushRightSurface,
  type RightSurface,
} from "@/components/thread/right-surface";

describe("single right surface stack", () => {
  it("returns from file preview to the surface it came from", () => {
    const tools: RightSurface = { kind: "tools" };
    const file: RightSurface = { kind: "file", path: "reports/sources.md" };

    const withTools = pushRightSurface([WORKBENCH_SURFACE], tools);
    const withFile = pushRightSurface(withTools, file);

    expect(withFile).toEqual([WORKBENCH_SURFACE, tools, file]);
    expect(popRightSurface(withFile)).toEqual([WORKBENCH_SURFACE, tools]);
    expect(popRightSurface(popRightSurface(withFile))).toEqual([WORKBENCH_SURFACE]);
  });

  it("does not duplicate the same adjacent surface and never pops the workbench base", () => {
    const file: RightSurface = { kind: "file", path: "a.md" };
    const once = pushRightSurface([WORKBENCH_SURFACE], file);
    expect(pushRightSurface(once, file)).toEqual(once);
    expect(popRightSurface([WORKBENCH_SURFACE])).toEqual([WORKBENCH_SURFACE]);
  });

  it("returns from tools to the surface underneath", () => {
    const file: RightSurface = { kind: "file", path: "a.md" };
    const tools: RightSurface = { kind: "tools" };
    const stack = pushRightSurface(pushRightSurface([WORKBENCH_SURFACE], file), tools);

    expect(stack.at(-1)).toEqual(tools);
    expect(popRightSurface(stack)).toEqual([WORKBENCH_SURFACE, file]);
  });

  it("stacks a different file and collapses only the duplicate top", () => {
    const fileA: RightSurface = { kind: "file", path: "a.md" };
    const fileB: RightSurface = { kind: "file", path: "b.md" };

    const stack = pushRightSurface(pushRightSurface([WORKBENCH_SURFACE], fileA), fileB);
    expect(stack.at(-1)).toEqual(fileB);
    expect(stack).toEqual([WORKBENCH_SURFACE, fileA, fileB]);
    expect(pushRightSurface(stack, fileB)).toEqual(stack);
  });
});
