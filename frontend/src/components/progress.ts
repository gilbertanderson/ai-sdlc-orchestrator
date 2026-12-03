import type { AgentEvent, RunSnapshot } from "../types";

export type LaneState = "idle" | "working" | "done" | "skipped" | "stopped";
export type StepState = "pending" | "active" | "waiting" | "done" | "skipped" | "failed";

export const AGENTS = [
  { agent: "summarizer", planKey: "summarize", short: "Summary" },
  { agent: "tests", planKey: "tests", short: "Tests" },
  { agent: "security", planKey: "security", short: "Security" },
] as const;

export function plannedAgents(run: RunSnapshot): string[] | null {
  const plan = run.events.find((e) => e.agent === "planner" && e.phase === "plan" && Array.isArray(e.data.agents));
  return (plan?.data.agents as string[] | undefined) ?? null;
}

/**
 * One agent's state. In a failed run, an agent that had started but not finished is
 * "stopped", and one that never started stays "idle" rather than looking skipped.
 */
export function laneState(
  events: AgentEvent[],
  planned: string[] | null,
  planKey: string | null,
  runActive: boolean,
  failed = false,
): LaneState {
  if (planKey && planned && !planned.includes(planKey)) return "skipped";
  if (events.some((e) => e.phase === "done") || (planKey === null && planned)) return "done";
  if (failed) return events.length ? "stopped" : "idle";
  if (events.length === 0) return runActive ? "idle" : "skipped";
  return runActive ? "working" : "done";
}

export interface Progress {
  percent: number;
  steps: { id: "plan" | "agents" | "review" | "done"; label: string; state: StepState }[];
  agents: { short: string; state: LaneState }[];
  /** The latest thing an agent said while the run is going, for the one-line status. */
  current: AgentEvent | null;
  /** Short text for assistive tech and the bar's caption. */
  summary: string;
}

const PLAN_SHARE = 15;
const AGENTS_END = 82;
const REVIEW_AT = 86;
const FINISHING_AT = 94;

/**
 * Where a run stands, from its events and status alone, so the live dashboard and
 * the replay show the same thing. `fraction` (0 to 1), when given, is how far a
 * replay has played; it only ever moves the bar forward.
 */
export function computeProgress(run: RunSnapshot, fraction?: number): Progress {
  const running = run.status === "running";
  const planned = plannedAgents(run);
  const reviewing = run.status === "awaiting_review";
  const finishing = running && run.review !== null && run.report === null;
  const done = run.status === "done";
  const failed = run.status === "error";
  const pastAgents = reviewing || finishing || done;

  const agents = AGENTS.map((a) => {
    const events = run.events.filter((e) => e.agent === a.agent);
    const state = pastAgents && planned?.includes(a.planKey) ? "done" : laneState(events, planned, a.planKey, running && !pastAgents, failed);
    return { short: a.short, state, events: events.length };
  });
  const active = agents.filter((a) => a.state !== "skipped");

  let percent: number;
  if (done) percent = 100;
  else if (finishing) percent = FINISHING_AT;
  else if (reviewing) percent = REVIEW_AT;
  else if (!planned) percent = Math.min(PLAN_SHARE - 3, 4 + run.events.length * 3);
  else {
    const share = (AGENTS_END - PLAN_SHARE) / Math.max(active.length, 1);
    // An agent at work earns part of its share per event, never all of it.
    const earned = active.reduce((sum, a) => sum + (a.state === "done" ? 1 : Math.min(0.85, a.events * 0.18)), 0);
    percent = PLAN_SHARE + share * earned;
  }
  if (fraction !== undefined && !pastAgents) percent = Math.max(percent, Math.min(AGENTS_END, fraction * AGENTS_END));
  if (run.status === "error") percent = Math.max(percent, 0);
  percent = Math.round(Math.min(100, Math.max(0, percent)));

  const stepState = (isDone: boolean, isActive: boolean, isFailed = false): StepState =>
    isDone ? "done" : isFailed ? "failed" : isActive ? "active" : "pending";
  const steps: Progress["steps"] = [
    { id: "plan", label: "Plan", state: stepState(planned !== null, running && !planned, failed && !planned) },
    { id: "agents", label: "Agents", state: stepState(pastAgents, running && planned !== null && !pastAgents, failed && planned !== null && !pastAgents) },
    { id: "review", label: "Your review", state: finishing || done ? "done" : reviewing ? "waiting" : "pending" },
    { id: "done", label: "Done", state: stepState(done, finishing) },
  ];

  const current = running && !pastAgents ? [...run.events].reverse().find((e) => e.agent !== "orchestrator") ?? null : null;
  const working = agents.filter((a) => a.state === "working").map((a) => a.short.toLowerCase());
  const summary = done
    ? "Finished"
    : finishing
      ? "Preparing the outputs"
      : reviewing
        ? "Waiting for your review"
        : run.status === "error"
          ? "The run failed"
          : !planned
            ? "Planning which agents to run"
            : working.length
              ? `Agents working: ${working.join(", ")}`
              : "Agents working";

  return { percent, steps, agents: agents.map(({ short, state }) => ({ short, state })), current, summary };
}

export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
