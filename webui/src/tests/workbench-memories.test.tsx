import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import i18n from "@/i18n";
import { WorkbenchMemories } from "@/components/workbench/workbench-context";
import type { SessionWorkbenchSnapshot } from "@/components/workbench/session-workbench-api";

const WORKSPACE_ID = "52b68c894e474e6be9b5004e9157a99e";

function snapshot(
  memories: SessionWorkbenchSnapshot["memories"],
  extra: Partial<SessionWorkbenchSnapshot> = {},
): SessionWorkbenchSnapshot {
  return {
    schema_version: 1, session_key: "websocket:a", updated_at: null, goal: null,
    tasks: [], plan: null, agents: [], memories, skills: [], mcp: [], limitations: [],
    ...extra,
  };
}

beforeEach(async () => {
  await i18n.changeLanguage("zh-CN");
});
afterEach(cleanup);

describe("工作台记忆条目", () => {
  it("长期记忆显示归属工作区，全局记忆单独标注", () => {
    render(<WorkbenchMemories snapshot={snapshot([
      { id: "m1", kind: "long_term", title: "部署顺序约定", content: "先 pnpm install 再 pnpm test",
        source: "session:websocket:a", updated_at: null, persisted: true,
        workspace_id: WORKSPACE_ID, is_global: false },
      { id: "m2", kind: "long_term", title: "回复语言偏好", content: "回复用中文",
        source: "session:websocket:a", updated_at: null, persisted: true,
        workspace_id: "default", is_global: true },
    ])} />);

    expect(screen.getByText(`归属：工作区 ${WORKSPACE_ID.slice(0, 8)}`)).toBeInTheDocument();
    expect(screen.getByText("归属：全局记忆")).toBeInTheDocument();
  });

  it("按会话反查到的记忆标为「本会话抽取」，情节关联仍标「会话经历」", () => {
    render(<WorkbenchMemories snapshot={snapshot([
      { id: "m1", kind: "long_term", title: "会话反查", content: "c1",
        source: "session:websocket:a", updated_at: null, persisted: true },
      { id: "m2", kind: "long_term", title: "情节关联", content: "c2",
        source: "episode:ep-1", updated_at: null, persisted: true },
    ])} />);

    expect(screen.getByText(/本会话抽取/)).toBeInTheDocument();
    expect(screen.getByText(/会话经历 ep-1/)).toBeInTheDocument();
  });

  it("运行时记忆按「类型 → 来源 → 重要度 → 分支」展示，关键级单独强调", () => {
    render(<WorkbenchMemories snapshot={snapshot([
      { id: "r1", kind: "working", title: "回复先给结论", content: "回复先给结论",
        source: "runtime_memory:memory", updated_at: null, persisted: true,
        workspace_id: "default", is_global: true, importance: "critical", branches: ["main", "dev"] },
      { id: "r2", kind: "working", title: "称呼偏好", content: "称呼我为小华",
        source: "runtime_memory:user", updated_at: null, persisted: true,
        workspace_id: "default", is_global: true, importance: "normal", branches: [] },
    ])} />);

    expect(screen.getAllByText("工作记忆")).toHaveLength(2);
    expect(screen.getByText("本项目工作规则")).toBeInTheDocument();
    expect(screen.getAllByText(/用户画像/)).toHaveLength(2);
    expect(screen.getByText("关键")).toHaveClass("text-amber-700");
    expect(screen.getByText("普通")).not.toHaveClass("text-amber-700");
    expect(screen.getByText("仅分支 main, dev")).toBeInTheDocument();
    // r2 的 branches 为空，不渲染分支范围。
    expect(screen.getAllByText(/仅分支/)).toHaveLength(1);
  });

  it("运行时条目的徽章顺序固定：类型、来源、重要度、分支", () => {
    render(<WorkbenchMemories snapshot={snapshot([
      { id: "r1", kind: "working", title: "回复先给结论", content: "回复先给结论",
        source: "runtime_memory:memory", updated_at: null, persisted: true,
        workspace_id: "default", is_global: true, importance: "critical", branches: ["main", "dev"] },
    ])} />);

    const badges = Array.from(screen.getByText("工作记忆").closest("div")!.children)
      .map((node) => node.textContent ?? "");
    expect(badges.slice(0, 4)).toEqual(["工作记忆", "本项目工作规则", "关键", "仅分支 main, dev"]);
  });

  it("英文界面使用英文标签，并对同一份运行时条目生效", async () => {
    await i18n.changeLanguage("en");
    try {
      render(<WorkbenchMemories snapshot={snapshot([
        { id: "r1", kind: "working", title: "Reply with conclusion", content: "Reply with conclusion",
          source: "runtime_memory:user", updated_at: null, persisted: true,
          workspace_id: "default", is_global: true, importance: "low", branches: ["main"] },
      ])} />);

      expect(screen.getByText("Working memory")).toBeInTheDocument();
      expect(screen.getByText("User profile")).toBeInTheDocument();
      expect(screen.getByText("Low")).toBeInTheDocument();
      expect(screen.getByText("Branches main")).toBeInTheDocument();
    } finally {
      cleanup();
      await i18n.changeLanguage("zh-CN");
    }
  });

  it("分支超过两个时折叠为 +N，并保留完整列表提示", () => {
    render(<WorkbenchMemories snapshot={snapshot([
      { id: "r3", kind: "working", title: "三分支规则", content: "三分支规则",
        source: "runtime_memory:memory", updated_at: null, persisted: true,
        workspace_id: "default", is_global: true, importance: "normal",
        branches: ["main", "dev", "release"] },
    ])} />);

    const branch = screen.getByText(/仅分支/);
    expect(branch).toHaveTextContent("仅分支 main, dev +1");
    expect(branch).toHaveAttribute("title", "main, dev, release");
  });

  it("运行时记忆被截断时提示还有多少条未显示", () => {
    render(<WorkbenchMemories snapshot={snapshot([], { runtime_memory_truncated: 8 })} />);
    expect(screen.getByText("另有 8 条运行时记忆未显示")).toBeInTheDocument();
  });
});
