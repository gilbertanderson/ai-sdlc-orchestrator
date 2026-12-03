import { useState } from "react";

import type { AgentEvent, RunSnapshot } from "../types";
import { laneState, plannedAgents, type LaneState } from "./progress";
import { StatusIcon } from "./RunProgress";

const LANES = [
  { agent: "planner", label: "Planner", blurb: "Reads the diff and picks agents", planKey: null },
  { agent: "summarizer", label: "PR summary", blurb: "Title, description, risk", planKey: "summarize" },
  { agent: "tests", label: "Test generation", blurb: "Write, run, read failures, retry", planKey: "tests" },
  { agent: "security", label: "Security scan", blurb: "Rules, then model review", planKey: "security" },
] as const;

function latestLine(events: AgentEvent[], state: LaneState, failed: boolean, blurb: string) {
  if (state === "skipped") return "Not needed for this diff";
  if (state === "idle" && failed) return "Didn't run because the run stopped";
  return events.at(-1)?.message ?? blurb;
}

export function AgentLanes({ run }: { run: RunSnapshot }) {
  const [details, setDetails] = useState(false);
  const planned = plannedAgents(run);
  const active = run.status === "running";
  const failed = run.status === "error";

  return (
    <div className="agents">
      <div className="agents__bar">
        <h2>Agents</h2>
        <button
          type="button"
          className="btn btn--ghost btn--small"
          aria-expanded={details}
          onClick={() => setDetails((open) => !open)}
        >
          {details ? "Hide details" : "Show details"}
        </button>
      </div>
      <div className="lanes">
        {LANES.map((lane) => {
          const events = run.events.filter((e) => e.agent === lane.agent);
          const state = laneState(events, planned, lane.planKey, active, failed);
          const label = state === "idle" && failed ? "not run" : state;
          return (
            <section key={lane.agent} className={`lane lane--${state}${details ? " lane--open" : ""}`} aria-label={lane.label}>
              <header className="lane__head">
                <StatusIcon state={state} />
                <h3>{lane.label}</h3>
                <p className="lane__latest">{latestLine(events, state, failed, lane.blurb)}</p>
                <span className="lane__state">{label}</span>
              </header>
              {state === "working" && <div className="lane__bar" aria-hidden />}
              <ol className="lane__events" hidden={!details}>
                  {events.map((e, i) => (
                    <EventItem key={i} e={e} />
                  ))}
                </ol>
            </section>
          );
        })}
      </div>
    </div>
  );
}

function EventItem({ e }: { e: AgentEvent }) {
  const code = typeof e.data.code === "string" ? e.data.code : null;
  const output = typeof e.data.output === "string" ? e.data.output : null;
  return (
    <li className="event">
      <span className={`phase phase--${e.phase}`}>{e.phase}</span>
      <span className="event__msg">{e.message}</span>
      {code && (
        <details>
          <summary>Test code</summary>
          <pre>{code}</pre>
        </details>
      )}
      {output && (
        <details>
          <summary>pytest output</summary>
          <pre>{output}</pre>
        </details>
      )}
    </li>
  );
}
