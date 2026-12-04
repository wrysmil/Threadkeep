import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AgentActivityCluster } from "@/components/thread/AgentActivityCluster";
import { ThreadMessages } from "@/components/thread/ThreadMessages";
import {
  SubagentExecutionEntry,
  SubagentExecutionEntryProvider,
  type SubagentExecutionEntryValue,
} from "@/components/thread/SubagentExecutionActivity";
import { SubagentExecutionChip } from "@/components/thread/SubagentExecutionChip";
import { parseGenericToolTrace } from "@/components/thread/activity/generic-tool-model";
import { executionStateFromSnapshot } from "@/features/subagent-execution/reducer";
import type {
  ExecutionActivity,
  ExecutionSnapshot,
  SubagentExecutionState,
} from "@/features/subagent-execution/types";
import i18n from "@/i18n";

function snapshot(overrides: Partial<ExecutionSnapshot> = {}): ExecutionSnapshot {
  return {
    invocationId: "inv-a",
    chatId: "chat-1",
    parentTurnId: "turn-1",
    parentToolCallId: "call-a",
    agentId: "researcher",
    agentName: "调研助手",
    title: "查询近期金价",
    instructionSummary: "查询公开报价资料，并保留日期、单位和来源。",
    mode: "background",
    status: "running",
    phase: "tools",
    createdAt: "2026-10-18T08:00:00Z",
    startedAt: "2026-10-18T08:00:01Z",
    finishedAt: null,
    queueDurationMs: 1000,
    durationMs: null,
    lastAction: "搜索网页",
    completedToolCount: 2,
    lastSeq: 3,
    result: null,
    activities: [],
    ...overrides,
  };
}

function activity(overrides: Partial<ExecutionActivity> = {}): ExecutionActivity {
  return {
    activityId: "activity-a",
    kind: "tool",
    toolName: "web_search",
    status: "running",
    label: "搜索网页",
    startedAt: "2026-10-18T08:00:05Z",
    finishedAt: null,
    detail: null,
    output: null,
    ...overrides,
  };
}

function state(overrides: Partial<ExecutionSnapshot> = {}): SubagentExecutionState {
  const value = snapshot(overrides);
  return {
    ...executionStateFromSnapshot(value),
    activities: value.activities,
  };
}

function entryValue(
  executions: SubagentExecutionState[],
  onOpen = vi.fn(),
  agentIconById: Record<string, string> = {},
  revealRequest: SubagentExecutionEntryValue["revealRequest"] = null,
): SubagentExecutionEntryValue {
  return {
    capability: true,
    byInvocationId: Object.fromEntries(
      executions.map((execution) => [execution.snapshot.invocationId, execution]),
    ),
    invocationIdByToolCallId: Object.fromEntries(
      executions.map((execution) => [
        execution.snapshot.parentToolCallId,
        execution.snapshot.invocationId,
      ]),
    ),
    agentIconById,
    revealRequest,
    onOpen,
  };
}

const spawnMessage = {
  id: "trace-1",
  role: "tool" as const,
  kind: "trace" as const,
  content: 'spawn({"label":"查询近期金价","task":"private task"})',
  traces: ['spawn({"label":"查询近期金价","task":"private task"})'],
  toolEvents: [{
    phase: "start",
    call_id: "call-a",
    name: "spawn",
    arguments: { label: "查询近期金价", task: "private task" },
  }],
  createdAt: 1,
};

describe("SubagentExecutionEntry", () => {
  it("opens the matched invocation from spawn call_id without title guessing", () => {
    const trace = parseGenericToolTrace(
      'spawn({"label":"查询近期金价","task":"private task that must not render"})',
    )!;

    render(
      <SubagentExecutionEntryProvider value={entryValue([state()])}>
        <SubagentExecutionEntry
          item={{ trace, status: "running", toolCallId: "call-a" }}
        />
      </SubagentExecutionEntryProvider>,
    );

    const entry = screen.getByTestId("subagent-execution-entry");
    expect(entry).toHaveAccessibleName(/调研助手.*查询近期金价.*Running/);
    expect(entry).toHaveAttribute("data-invocation-id", "inv-a");
    expect(screen.queryByText(/private task/)).toBeNull();
  });

  it("joins a spawn trace through call_id in the real activity cluster", () => {
    render(
      <SubagentExecutionEntryProvider value={entryValue([state()])}>
        <AgentActivityCluster
          messages={[spawnMessage]}
          isTurnStreaming
          hasBodyBelow={false}
        />
      </SubagentExecutionEntryProvider>,
    );

    const entry = screen.getByTestId("subagent-execution-entry");
    expect(entry).toHaveAttribute("data-invocation-id", "inv-a");
    expect(screen.queryByText(/private task/)).toBeNull();
  });

  it("keeps an old gateway spawn row visually unchanged without a no-detail affordance", () => {
    const trace = parseGenericToolTrace(
      'spawn({"label":"旧网关任务","task":"private task"})',
    )!;

    render(
      <SubagentExecutionEntryProvider value={{ ...entryValue([]), capability: false }}>
        <SubagentExecutionEntry item={{ trace, status: "done", toolCallId: "old-call" }} />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.queryByText(i18n.t("thread.subagentExecution.unavailable"))).toBeNull();
    expect(screen.getByText(/Delegated task/)).toBeInTheDocument();
  });

  it("keeps legacy spawn rows unchanged and marks unavailable details", () => {
    const trace = parseGenericToolTrace(
      'spawn({"label":"历史任务","task":"private task"})',
    )!;

    render(
      <SubagentExecutionEntryProvider value={entryValue([])}>
        <SubagentExecutionEntry item={{ trace, status: "done", toolCallId: "legacy-call" }} />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.getByText(i18n.t("thread.subagentExecution.unavailable"))).toBeInTheDocument();
    expect(screen.queryByTestId("subagent-execution-entry")).toBeNull();
  });
});

describe("SubagentExecutionEntry 状态", () => {
  it("终态入口不再显示过时的进行中文案，只保留已完成工具数", () => {
    const finished = state({
      status: "succeeded",
      phase: "finalizing",
      lastAction: "正在整理结果",
      completedToolCount: 1,
      finishedAt: "2026-10-18T08:00:09Z",
      durationMs: 9000,
    });
    const trace = parseGenericToolTrace('spawn({"label":"查询近期金价"})')!;

    render(
      <SubagentExecutionEntryProvider value={entryValue([finished])}>
        <SubagentExecutionEntry item={{ trace, status: "done", toolCallId: "call-a" }} />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.queryByText(/正在整理结果/)).toBeNull();
    const row = screen.getByTestId("subagent-execution-entry");
    expect(row).toHaveAttribute("data-status", "succeeded");
    expect(row).toHaveTextContent(i18n.t("thread.subagentExecution.status.succeeded"));
  });

  it("运行中默认展开时间线，行内可展开参数与输出", async () => {
    const user = userEvent.setup();
    const execution = state({ activities: [activity({ status: "succeeded", output: "hits=3" })] });
    render(
      <SubagentExecutionEntryProvider value={entryValue([execution])}>
        <SubagentExecutionEntry invocationId="inv-a" />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.getByTestId("subagent-execution-inline-timeline")).toBeInTheDocument();
    expect(screen.getByTestId("subagent-execution-entry")).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    await user.click(
      screen.getByRole("button", { name: i18n.t("thread.subagentExecution.detailToggle") }),
    );
    expect(screen.getByText("hits=3")).toBeVisible();
  });

  it("终态自动收起并只给一行结果，「查看完整」改为内联展开", async () => {
    const user = userEvent.setup();
    const finished = state({
      status: "succeeded",
      phase: "finalizing",
      finishedAt: "2026-10-18T08:00:09Z",
      durationMs: 9000,
      activities: [activity({ status: "succeeded", finishedAt: "2026-10-18T08:00:07Z" })],
      result: {
        summary: "## 结论\n金价近期上涨。\n\n- 来源 A\n- 来源 B",
        truncated: false,
        stopReason: "stop",
        errorCode: null,
        errorMessage: null,
      },
    });

    render(
      <SubagentExecutionEntryProvider value={entryValue([finished])}>
        <SubagentExecutionEntry invocationId="inv-a" />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.queryByTestId("subagent-execution-inline-timeline")).toBeNull();
    expect(screen.getByTestId("subagent-execution-result-line")).toHaveTextContent(
      "金价近期上涨。",
    );

    await user.click(
      screen.getByRole("button", { name: i18n.t("thread.subagentExecution.viewFull") }),
    );
    const full = screen.getByTestId("subagent-execution-full-result");
    expect(full).toBeVisible();
    expect(full).toHaveTextContent("来源 A");
    expect(screen.queryByTestId("subagent-execution-inline-timeline")).toBeNull();

    await user.click(
      screen.getByRole("button", { name: i18n.t("thread.subagentExecution.collapseFull") }),
    );
    expect(screen.queryByTestId("subagent-execution-full-result")).toBeNull();
  });

  it("用户手动展开终态后不再自动收起", async () => {
    const user = userEvent.setup();
    const finished = state({
      status: "succeeded",
      finishedAt: "2026-10-18T08:00:09Z",
      durationMs: 9000,
      activities: [activity({ status: "succeeded", finishedAt: "2026-10-18T08:00:07Z" })],
    });

    render(
      <SubagentExecutionEntryProvider value={entryValue([finished])}>
        <SubagentExecutionEntry invocationId="inv-a" />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.queryByTestId("subagent-execution-inline-timeline")).toBeNull();
    await user.click(screen.getByTestId("subagent-execution-toggle"));
    expect(screen.getByTestId("subagent-execution-inline-timeline")).toBeInTheDocument();
  });

  it("chip 跳转请求会强制展开对应内联块", () => {
    const finished = state({
      status: "succeeded",
      finishedAt: "2026-10-18T08:00:09Z",
      durationMs: 9000,
      activities: [activity({ status: "succeeded", finishedAt: "2026-10-18T08:00:07Z" })],
    });

    render(
      <SubagentExecutionEntryProvider
        value={entryValue([finished], vi.fn(), {}, { invocationId: "inv-a", seq: 1 })}
      >
        <SubagentExecutionEntry invocationId="inv-a" />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.getByTestId("subagent-execution-inline-timeline")).toBeInTheDocument();
  });

  it("shows tool output for the matching turn even when the spawn trace is absent", async () => {
    const user = userEvent.setup();
    const execution = state({ activities: [activity({ status: "succeeded", output: "hits=3" })] });
    const otherTurn = state({ invocationId: "inv-other", parentTurnId: "turn-other" });
    render(
      <SubagentExecutionEntryProvider value={entryValue([execution, otherTurn])}>
        <ThreadMessages
          messages={[
            { id: "prompt", role: "user", content: "Research", turnId: "turn-1", createdAt: 1 },
            { id: "trace", role: "tool", kind: "trace", content: "exec()", turnId: "turn-1", createdAt: 2 },
          ]}
          isStreaming
          activeTurnId="turn-1"
        />
      </SubagentExecutionEntryProvider>,
    );

    const row = screen.getByTestId("subagent-execution-entry");
    expect(row).toHaveAttribute("data-invocation-id", "inv-a");
    await user.click(
      screen.getByRole("button", { name: i18n.t("thread.subagentExecution.detailToggle") }),
    );
    expect(screen.getByText("hits=3")).toBeVisible();
  });

  it("keeps a single entry when the parent tool trace is present", () => {
    render(
      <SubagentExecutionEntryProvider value={entryValue([state()])}>
        <ThreadMessages messages={[{ ...spawnMessage, turnId: "turn-1" }]} />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.getAllByTestId("subagent-execution-entry")).toHaveLength(1);
  });

  it("活动簇折叠时主聊天仍保留可点击的 Agent 活动行", () => {
    render(
      <SubagentExecutionEntryProvider value={entryValue([state()])}>
        <AgentActivityCluster
          messages={[spawnMessage]}
          isTurnStreaming={false}
          hasBodyBelow={false}
        />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.queryByTestId("agent-activity-scroll")).toBeNull();
    expect(screen.getByTestId("subagent-execution-entries")).toBeInTheDocument();

    const row = screen.getByTestId("subagent-execution-entry");
    expect(row).toHaveAttribute("data-invocation-id", "inv-a");
    expect(row).toHaveAttribute("data-status", "running");
    expect(row).toHaveTextContent("调研助手");
    expect(row).toHaveTextContent("查询近期金价");
    expect(row).toHaveTextContent(i18n.t("thread.subagentExecution.status.running"));
    expect(screen.getByTestId("subagent-execution-running-spinner")).toBeInTheDocument();
    expect(row.querySelector('img[src="/icons/agent-bot.svg"]')).not.toBeNull();
  });

  it("用档案配置的图标，并标出是哪个 Agent", () => {
    const profiled = state({
      invocationId: "inv-a",
      parentToolCallId: "call-a",
      agentId: "researcher",
      agentName: "资料研究",
    });

    render(
      <SubagentExecutionEntryProvider
        value={entryValue([profiled], vi.fn(), { researcher: "🔬" })}
      >
        <AgentActivityCluster
          messages={[spawnMessage]}
          isTurnStreaming={false}
          hasBodyBelow={false}
        />
      </SubagentExecutionEntryProvider>,
    );

    const row = screen.getByTestId("subagent-execution-entry");
    expect(row).toHaveTextContent("资料研究");
    expect(row).toHaveTextContent("🔬");
    expect(row.querySelector('img[src="/icons/agent-bot.svg"]')).toBeNull();
  });

  it("没有档案的调用显示通用 Agent 与默认图标", () => {
    const generic = state({
      invocationId: "inv-a",
      parentToolCallId: "call-a",
      agentId: null,
      agentName: "子 Agent",
    });

    render(
      <SubagentExecutionEntryProvider value={entryValue([generic])}>
        <AgentActivityCluster
          messages={[spawnMessage]}
          isTurnStreaming={false}
          hasBodyBelow={false}
        />
      </SubagentExecutionEntryProvider>,
    );

    const row = screen.getByTestId("subagent-execution-entry");
    expect(row).toHaveTextContent(i18n.t("thread.subagentExecution.genericAgent"));
    expect(row).not.toHaveTextContent("子 Agent ·");
    expect(row.querySelector('img[src="/icons/agent-bot.svg"]')).not.toBeNull();
  });

  it("运行中／运行错误／运行完成三种状态都在活动行里可读", () => {
    const executions = [
      state({ invocationId: "inv-run", parentToolCallId: "call-a", status: "running" }),
      state({
        invocationId: "inv-fail",
        parentToolCallId: "call-b",
        status: "failed",
        errorCode: "MODEL_ERROR",
        errorMessage: "model unavailable",
      }),
      state({
        invocationId: "inv-done",
        parentToolCallId: "call-c",
        status: "succeeded",
        phase: "finalizing",
        finishedAt: "2026-10-18T08:00:09Z",
        durationMs: 8000,
      }),
    ];
    const messages = ["call-a", "call-b", "call-c"].map((callId, index) => {
      const trace = `spawn({"label":"任务${index + 1}","task":"private task"})`;
      return {
        id: `trace-${index + 1}`,
        role: "tool" as const,
        kind: "trace" as const,
        content: trace,
        traces: [trace],
        toolEvents: [{
          phase: "start",
          call_id: callId,
          name: "spawn",
          arguments: { label: `任务${index + 1}`, task: "private task" },
        }],
        createdAt: index + 1,
      };
    });

    render(
      <SubagentExecutionEntryProvider value={entryValue(executions)}>
        <AgentActivityCluster
          messages={messages}
          isTurnStreaming={false}
          hasBodyBelow={false}
        />
      </SubagentExecutionEntryProvider>,
    );

    const rows = screen.getAllByTestId("subagent-execution-entry");
    expect(rows).toHaveLength(3);
    const textByStatus = Object.fromEntries(
      rows.map((row) => [row.getAttribute("data-status"), row.textContent ?? ""]),
    );
    expect(textByStatus.running).toContain(i18n.t("thread.subagentExecution.status.running"));
    expect(textByStatus.failed).toContain(i18n.t("thread.subagentExecution.status.failed"));
    expect(textByStatus.succeeded).toContain(i18n.t("thread.subagentExecution.status.succeeded"));
  });

  it("旧 gateway 未声明能力时保留原有 generic 行，不渲染卡片控件", () => {
    render(
      <SubagentExecutionEntryProvider value={{ ...entryValue([]), capability: false }}>
        <AgentActivityCluster
          messages={[spawnMessage]}
          isTurnStreaming={false}
          hasBodyBelow={false}
        />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.queryByTestId("subagent-execution-entry")).toBeNull();
    expect(screen.getAllByTestId("activity-step").length).toBeGreaterThan(0);
  });

  it("旧历史没有可关联调用时标注暂无执行详情，不渲染卡片控件", () => {
    render(
      <SubagentExecutionEntryProvider value={entryValue([])}>
        <AgentActivityCluster
          messages={[spawnMessage]}
          isTurnStreaming={false}
          hasBodyBelow={false}
        />
      </SubagentExecutionEntryProvider>,
    );

    expect(screen.queryByTestId("subagent-execution-entry")).toBeNull();
    expect(screen.getByTestId("subagent-execution-unavailable")).toBeInTheDocument();
  });
});

describe("SubagentExecutionChip", () => {
  it("只在有子 Agent 调用时出现，点击列表项定位内联块", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();

    const { rerender } = render(
      <SubagentExecutionChip executions={[]} onOpen={onOpen} />,
    );
    expect(screen.queryByTestId("subagent-execution-chip")).toBeNull();

    rerender(<SubagentExecutionChip executions={[state()]} onOpen={onOpen} />);
    const chip = screen.getByTestId("subagent-execution-chip");
    expect(chip).toHaveTextContent(i18n.t("thread.subagentExecution.chip", { count: 1 }));

    await user.click(chip);
    await user.click(screen.getByTestId("subagent-execution-chip-item-inv-a"));
    expect(onOpen).toHaveBeenCalledWith("inv-a");
  });
});
