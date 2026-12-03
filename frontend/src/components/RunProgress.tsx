import { useEffect, useRef, useState } from "react";

import type { RunSnapshot } from "../types";
import { clock, computeProgress, type LaneState, type StepState } from "./progress";

const AGENT_NAME: Record<string, string> = {
  planner: "Planner",
  summarizer: "PR summary",
  tests: "Tests",
  security: "Security",
};

/** A spinning ring while working, a check when done, a dashed ring when skipped, a cross when stopped. */
export function StatusIcon({ state, size = 16 }: { state: StepState | LaneState; size?: number }) {
  const s = state === "active" || state === "working" ? "active" : state === "idle" ? "pending" : state === "stopped" ? "failed" : state;
  if (s === "waiting")
    return (
      <svg className="sicon sicon--waiting" width={size} height={size} viewBox="0 0 16 16" aria-hidden focusable="false">
        <circle cx="8" cy="8" r="6" />
        <circle className="sicon__dot" cx="8" cy="8" r="2.4" />
      </svg>
    );
  return (
    <svg className={`sicon sicon--${s}`} width={size} height={size} viewBox="0 0 16 16" aria-hidden focusable="false">
      {s === "done" ? (
        <>
          <circle cx="8" cy="8" r="7" />
          <path d="M4.8 8.3l2.1 2.1 4.3-4.6" />
        </>
      ) : s === "failed" ? (
        <>
          <circle cx="8" cy="8" r="6.5" />
          <path d="M5.6 5.6l4.8 4.8M10.4 5.6l-4.8 4.8" />
        </>
      ) : s === "active" ? (
        <>
          <circle className="sicon__track" cx="8" cy="8" r="6" />
          <circle className="sicon__arc" cx="8" cy="8" r="6" pathLength="100" />
        </>
      ) : (
        <circle cx="8" cy="8" r="6" />
      )}
    </svg>
  );
}

/**
 * Time the run has been going. It starts from when the run began, so a page opened
 * mid-run shows the real age, and it only counts while the run is running and not
 * paused, so it holds still for a paused replay or a person reviewing.
 */
function useElapsed(run: RunSnapshot, paused: boolean): number {
  const running = run.status === "running" && !paused;
  const [elapsed, setElapsed] = useState(() => Math.max(0, Date.now() / 1000 - run.created));
  const last = useRef<number | null>(null);

  useEffect(() => {
    setElapsed(Math.max(0, Date.now() / 1000 - run.created));
  }, [run.id, run.created]);

  useEffect(() => {
    if (!running) return;
    last.current = Date.now();
    const add = () => {
      const now = Date.now();
      const before = last.current ?? now;
      last.current = now;
      setElapsed((e) => e + (now - before) / 1000);
    };
    const t = setInterval(add, 250);
    return () => {
      clearInterval(t);
      add();
      last.current = null;
    };
  }, [running, run.id]);

  return elapsed;
}

/**
 * The run at a glance: a stepper (plan, agents, review, done), one determinate bar
 * that shimmers while agents work, the elapsed time, and what's happening now.
 */
export function RunProgress({ run, fraction, paused = false }: { run: RunSnapshot; fraction?: number; paused?: boolean }) {
  const p = computeProgress(run, fraction);
  const elapsed = useElapsed(run, paused);
  const running = run.status === "running" && !paused;
  const failed = run.status === "error";

  return (
    <section className={`progress${running ? " progress--running" : ""}${failed ? " progress--error" : ""}`} aria-label="Run progress">
      <ol className="stepper">
        {p.steps.map((step) => (
          <li key={step.id} className={`step step--${step.state}`} aria-current={step.state === "active" || step.state === "waiting" ? "step" : undefined}>
            <StatusIcon state={step.state} size={18} />
            <span className="step__label">
              {step.label}
              <span className="sr-only">: {step.state === "active" ? "in progress" : step.state === "waiting" ? "waiting for you" : step.state}</span>
            </span>
            {step.id === "agents" && (
              <span className="step__agents">
                {p.agents.map((a) => (
                  <span key={a.short} className={`chip chip--${a.state}`} title={`${a.short}: ${a.state}`}>
                    <StatusIcon state={a.state} size={11} />
                    {a.short}
                  </span>
                ))}
              </span>
            )}
          </li>
        ))}
      </ol>

      <div
        className="bar"
        role="progressbar"
        aria-label="Run progress"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={p.percent}
        aria-valuetext={`${p.percent}%: ${p.summary}`}
      >
        <div className="bar__fill" style={{ width: `${p.percent}%` }} />
      </div>

      <div className="progress__meta">
        <span className="progress__now">
          {running && <span className="spinner" aria-hidden />}
          {p.current ? (
            <>
              <strong>{AGENT_NAME[p.current.agent] ?? p.current.agent}</strong>
              <span className="progress__msg">{p.current.message}</span>
            </>
          ) : (
            <span>{p.summary}</span>
          )}
        </span>
        <span className="progress__nums">
          <span>{p.percent}%</span>
          <span aria-label={`Elapsed ${clock(elapsed)}`}>{clock(elapsed)}</span>
        </span>
      </div>
    </section>
  );
}
