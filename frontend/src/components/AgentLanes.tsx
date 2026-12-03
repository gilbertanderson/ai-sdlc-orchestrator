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
        const latest = events.at(-1)?.message ?? (state === "skipped" ? "Not needed for this diff" : failed ? "Didn't run because the run stopped" : lane.blurb);
        return (
          <section key={lane.agent} className={`lane lane--${state}`} aria-label={lane.label}>
            <details className="lane__details" open={state === "stopped" || undefined}>
              <summary className="lane__head" title={lane.blurb}>
                <StatusIcon state={state} />
                <h3>{lane.label}</h3>
                <span className="lane__latest">{latest}</span>
                <span className="lane__state">{label}</span>
              </summary>
              <ol className="lane__events">
                {events.map((e, i) => (
                  <EventItem key={i} e={e} />
                ))}
                {events.length === 0 && <li className="muted">{lane.blurb}</li>}
              </ol>
            </details>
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
