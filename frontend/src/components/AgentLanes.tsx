import type { AgentEvent, RunSnapshot } from "../types";
import { laneState, plannedAgents } from "./progress";
import { StatusIcon } from "./RunProgress";

const LANES = [
  { agent: "planner", label: "Planner", blurb: "Reads the diff and picks agents", planKey: null },
  { agent: "summarizer", label: "PR summary", blurb: "Title, description, risk", planKey: "summarize" },
  { agent: "tests", label: "Test generation", blurb: "Write, run, read failures, retry", planKey: "tests" },
  { agent: "security", label: "Security scan", blurb: "Rules, then model review", planKey: "security" },
] as const;

export function AgentLanes({ run }: { run: RunSnapshot }) {
  const planned = plannedAgents(run);
  const active = run.status === "running";
  const failed = run.status === "error";

  return (
    <div className="lanes">
      {LANES.map((lane) => {
        const events = run.events.filter((e) => e.agent === lane.agent);
        const state = laneState(events, planned, lane.planKey, active, failed);
        const label = state === "idle" && failed ? "not run" : state;
        return (
          <section key={lane.agent} className={`lane lane--${state}`} aria-label={lane.label}>
            <header className="lane__head">
              <StatusIcon state={state} />
              <div>
                <h3>{lane.label}</h3>
                <p>{lane.blurb}</p>
              </div>
              <span className="lane__state">{label}</span>
            </header>
            {state === "working" && <div className="lane__bar" aria-hidden />}
            <ol className="lane__events">
              {events.map((e, i) => (
                <EventItem key={i} e={e} />
              ))}
              {state === "skipped" && <li className="muted">Not needed for this diff</li>}
              {state === "idle" && failed && <li className="muted">Didn't run because the run stopped</li>}
            </ol>
          </section>
        );
      })}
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
