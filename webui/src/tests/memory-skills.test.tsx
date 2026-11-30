import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SkillsPanel, parseCaseLines } from "@/components/settings/memory/SkillsPanel";

const client = { baseUrl: "http://example.test" };

vi.mock("@/lib/api", () => ({
  listSkills: vi.fn(),
  listSkillVersions: vi.fn(),
  captureSkillVersion: vi.fn(),
  runSkillBacktest: vi.fn(),
  adoptSkill: vi.fn(),
  rollbackSkill: vi.fn(),
}));

vi.mock("@/lib/save-feedback", () => ({
  notifySaved: vi.fn(),
  notifySaveFailed: vi.fn(),
}));

vi.mock("@/providers/ClientProvider", () => ({
  useClient: () => ({ client, token: "token-1" }),
}));

import {
  listSkillVersions,
  listSkills,
  runSkillBacktest,
} from "@/lib/api";

afterEach(() => {
  vi.clearAllMocks();
});

function mockBasics() {
  vi.mocked(listSkills).mockResolvedValue({
    skills: [{ name: "demo-skill", version: 2, sha256: "abc", content_chars: 120 }],
  });
  vi.mocked(listSkillVersions).mockResolvedValue({
    skill_name: "demo-skill",
    versions: [
      {
        id: "skv-2",
        version: 2,
        sha256: "abc",
        source: "review",
        note: "采纳复盘建议",
        created_at: "2026-11-30T00:00:00Z",
        adopted_at: "2026-11-30T00:00:00Z",
      },
      {
        id: "skv-1",
        version: 1,
        sha256: "def",
        source: "workspace",
        note: "手动快照",
        created_at: "2026-11-29T00:00:00Z",
      },
    ],
  });
}

describe("parseCaseLines", () => {
  it("treats a leading star as a must check", () => {
    expect(parseCaseLines("*先读文件\n改完跑测试")).toEqual([
      { key: "case-1", checks: [{ text: "先读文件", must: true }] },
      { key: "case-2", checks: [{ text: "改完跑测试", must: false }] },
    ]);
  });
});

describe("SkillsPanel", () => {
  it("lists skills and their versions", async () => {
    mockBasics();
    render(<SkillsPanel />);
    expect(await screen.findByText("demo-skill · v2")).toBeInTheDocument();
    expect(await screen.findByText("v1")).toBeInTheDocument();
    expect(screen.getByText("手动快照")).toBeInTheDocument();
  });

  it("runs a paired backtest and shows the blocked verdict", async () => {
    mockBasics();
    vi.mocked(runSkillBacktest).mockResolvedValue({
      backtest: {
        id: "skb-1",
        skill_name: "demo-skill",
        baseline_version: 1,
        candidate_version: 0,
        verdict: "regressed",
        status: "completed",
        summary: "候选版本更差",
        accepted: false,
        baseline_score: 1,
        candidate_score: 0,
        regressions: ["case-1"],
        cases: [
          {
            key: "case-1",
            baseline_score: 1,
            candidate_score: 0,
            baseline_pass: true,
            candidate_pass: false,
          },
        ],
      },
      history: [
        {
          id: "skb-1",
          skill_name: "demo-skill",
          baseline_version: 1,
          candidate_version: 0,
          status: "completed",
          verdict: "regressed",
          summary: "候选版本更差",
          created_at: "2026-11-30T00:00:00Z",
        },
      ],
    });
    const user = userEvent.setup();
    render(<SkillsPanel />);
    await screen.findByText("demo-skill · v2");

    await user.type(
      screen.getByLabelText("回测用例（每行一条，* 开头为必选）"),
      "*先读文件",
    );
    await user.click(screen.getByRole("button", { name: "运行配对回测" }));

    await waitFor(() => {
      expect(runSkillBacktest).toHaveBeenCalledWith(client, {
        name: "demo-skill",
        cases: [{ key: "case-1", checks: [{ text: "先读文件", must: true }] }],
      });
    });
    const result = await screen.findByTestId("skill-backtest-result");
    expect(result).toHaveTextContent("有回归，已阻止采纳");
    expect(result).toHaveTextContent("回归用例：case-1");
    expect(screen.getByText("回测历史")).toBeInTheDocument();
  });

  it("requires at least one case before running", async () => {
    mockBasics();
    const user = userEvent.setup();
    render(<SkillsPanel />);
    await screen.findByText("demo-skill · v2");
    await user.click(screen.getByRole("button", { name: "运行配对回测" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("请先填写至少一条用例");
    expect(runSkillBacktest).not.toHaveBeenCalled();
  });
});
