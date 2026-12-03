import { act, render, screen } from "@testing-library/react";

import type { AgentEvent, RunSnapshot } from "../types";
import { clock, computeProgress, laneState } from "./progress";
import { RunProgress } from "./RunProgress";

const ev = (agent: AgentEvent["agent"], phase: AgentEvent["phase"], message = "", data = {}, ts = 100): AgentEvent => ({
  type: "event",
  agent,
  phase,
  message,
  data,
  ts,
});

const base: RunSnapshot = {
  id: "r",
  request: { repo: "/r", base: "main", head: "feat" },
  status: "running",
  created: 100,
  events: [],
  review: null,
  report: null,
  error: null,
};

const plan = ev("planner", "plan", "Running summarize, tests", { agents: ["summarize", "tests"] });

describe("computeProgress", () => {
  it("marks where a failed run stopped instead of showing agents as skipped", () => {
    const beforePlan = computeProgress({ ...base, status: "error", events: [ev("planner", "observe", "Reading the diff")] });
    expect(beforePlan.steps.map((s) => s.state)).toEqual(["failed", "pending", "pending", "pending"]);
    expect(beforePlan.agents.map((a) => a.state)).toEqual(["idle", "idle", "idle"]);
    expect(beforePlan.summary).toBe("The run failed");
    expect(laneState([ev("planner", "observe")], null, null, false, true)).toBe("stopped");

    const duringAgents = computeProgress({ ...base, status: "error", events: [plan, ev("summarizer", "observe", "Reading")] });
    expect(duringAgents.steps.map((s) => s.state)).toEqual(["done", "failed", "pending", "pending"]);
    expect(duringAgents.agents.map((a) => a.state)).toEqual(["stopped", "idle", "skipped"]);
  });

  it("starts in the plan step", () => {
    const p = computeProgress({ ...base, events: [ev("planner", "observe", "Reading the diff")] });
    expect(p.steps.map((s) => s.state)).toEqual(["active", "pending", "pending", "pending"]);
    expect(p.percent).toBeGreaterThan(0);
    expect(p.percent).toBeLessThan(15);
    expect(p.summary).toBe("Planning which agents to run");
    expect(p.current?.message).toBe("Reading the diff");
  });

  it("moves forward as agents work and skips the ones the planner dropped", () => {
    const planned = computeProgress({ ...base, events: [plan] });
    const working = computeProgress({ ...base, events: [plan, ev("summarizer", "observe"), ev("tests", "plan")] });
    const oneDone = computeProgress({ ...base, events: [plan, ev("summarizer", "done"), ev("tests", "execute")] });
    expect(planned.steps[1].state).toBe("active");
    expect(planned.percent).toBeLessThan(working.percent);
    expect(working.percent).toBeLessThan(oneDone.percent);
    expect(oneDone.percent).toBeLessThan(86);
    expect(oneDone.agents).toEqual([
      { short: "Summary", state: "done" },
      { short: "Tests", state: "working" },
      { short: "Security", state: "skipped" },
    ]);
    expect(oneDone.summary).toBe("Agents working: tests");
  });

  it("uses a replay's position to move the bar, never backward", () => {
    const run = { ...base, events: [plan] };
    expect(computeProgress(run, 0.9).percent).toBeGreaterThan(computeProgress(run).percent);
    expect(computeProgress(run, 0).percent).toBe(computeProgress(run).percent);
    expect(computeProgress(run, 1).percent).toBeLessThan(86);
  });

  it("covers review, finishing and done", () => {
    const review = { findings: [], tests: [], summary: null };
    const waiting = computeProgress({ ...base, status: "awaiting_review", events: [plan], review });
    expect(waiting.steps.map((s) => s.state)).toEqual(["done", "done", "waiting", "pending"]);
    expect(waiting.agents.filter((a) => a.state === "done")).toHaveLength(2);
    expect(waiting.current).toBeNull();
    const finishing = computeProgress({ ...base, status: "running", events: [plan], review });
    expect(finishing.steps.map((s) => s.state)).toEqual(["done", "done", "done", "active"]);
    expect(finishing.summary).toBe("Preparing the outputs");
    const done = computeProgress({ ...base, status: "done", events: [plan], review, report: {} as RunSnapshot["report"] });
    expect(done.percent).toBe(100);
    expect(done.steps.every((s) => s.state === "done")).toBe(true);
  });

  it("formats the clock", () => {
    expect(clock(0)).toBe("0:00");
    expect(clock(75.9)).toBe("1:15");
  });
});

describe("RunProgress", () => {
  it("exposes one labelled progress bar with the stage in words", () => {
    render(<RunProgress run={{ ...base, events: [plan, ev("tests", "execute", "Writing tests", {}, 112)] }} />);
    const bar = screen.getByRole("progressbar", { name: "Run progress" });
    expect(bar).toHaveAttribute("aria-valuetext", expect.stringMatching(/%: Agents working: tests$/));
    expect(screen.getByText("Writing tests")).toBeInTheDocument();
    expect(screen.getByText("Agents", { exact: false }).closest("li")).toHaveAttribute("aria-current", "step");
  });

  it("stops the clock and the spinner when paused", () => {
    const { container } = render(<RunProgress run={{ ...base, created: Date.now() / 1000, events: [plan] }} paused />);
    expect(container.querySelector(".spinner")).toBeNull();
    expect(screen.getByText("0:00")).toBeInTheDocument();
  });
});

describe("RunProgress clock", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("counts only while running and holds still when paused", async () => {
    const run = { ...base, created: Date.now() / 1000, events: [plan] };
    const { rerender } = render(<RunProgress run={run} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    expect(screen.getByText("0:05")).toBeInTheDocument();
    rerender(<RunProgress run={run} paused />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(screen.getByText("0:05")).toBeInTheDocument();
    rerender(<RunProgress run={run} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(screen.getByText("0:07")).toBeInTheDocument();
  });
});
