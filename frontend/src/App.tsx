import { useCallback, useEffect, useMemo, useState } from "react";

import { api, type RunListItem } from "./api";
import { AgentLanes } from "./components/AgentLanes";
import { ModelSettings, RunFailedPanel } from "./components/ModelSettings";
import { ReportPanel } from "./components/ReportPanel";
import { ReviewPanel } from "./components/ReviewPanel";
import { RunProgress } from "./components/RunProgress";
import { serverSource } from "./transport";
import type { ModelStatus, RunSnapshot } from "./types";
import { useRun } from "./useRun";

function cliFor(run: RunSnapshot) {
  if (run.request.demo) return "sdlc-orchestrator run --demo";
  return `sdlc-orchestrator run --repo ${run.request.repo ?? "."} --base ${run.request.base} --head ${run.request.head}`;
}

const STATUS_LABEL: Record<RunSnapshot["status"], string> = {
  running: "Agents working",
  awaiting_review: "Needs your review",
  done: "Finished",
  error: "Failed",
};

export default function App() {
  const [model, setModel] = useState<ModelStatus | null>(null);
  const [modelOpen, setModelOpen] = useState(false);
  const [branchOpen, setBranchOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [form, setForm] = useState({ repo: "", base: "main", head: "HEAD" });
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const source = useMemo(() => (selected ? serverSource(selected) : null), [selected]);
  const { run, connected, notice, sendReview } = useRun(source);

  const refresh = useCallback(() => api.listRuns().then(setRuns).catch(() => {}), []);

  useEffect(() => {
    api
      .model()
      .then((m) => {
        setModel(m);
        if (m.problem) setModelOpen(true);
      })
      .catch(() => setModel(null));
    refresh();
    const t = setInterval(refresh, 4000);
    return () => clearInterval(t);
  }, [refresh]);

  useEffect(() => {
    if (run?.status) refresh();
  }, [run?.status, refresh]);

  useEffect(() => {
    document.title = run ? `${STATUS_LABEL[run.status]} · FirstPass` : "FirstPass";
  }, [run?.status]);

  useEffect(() => {
    setCopied(false);
  }, [selected]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setModelOpen(false);
      setBranchOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const copyRunId = async (id: string) => {
    try {
      await navigator.clipboard.writeText(id);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  const start = async (body: Parameters<typeof api.startRun>[0]) => {
    setError(null);
    setStarting(true);
    try {
      const { id } = await api.startRun(body);
      setSelected(id);
      refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setStarting(false);
    }
  };

  const fixingRun = run?.status === "error" ? run : null;

  const retryWith = async (failed: RunSnapshot, next?: ModelStatus) => {
    if (next) {
      setModel(next);
      setModelOpen(false);
    }
    const { id } = await api.retryRun(failed.id);
    setSelected(id);
    refresh();
  };

  return (
    <div className="app">
      <aside className="side">
        <div className="brand">
          <span className="brand__mark" aria-hidden />
          <div>
            <h1>FirstPass</h1>
            <p className="muted">{model ? "PR preparation" : "API offline"}</p>
          </div>
        </div>

        <button className="btn btn--primary btn--block" disabled={starting} onClick={() => start({ demo: true })}>
          Run the demo
        </button>

        <button
          type="button"
          className="btn btn--ghost btn--block"
          aria-expanded={branchOpen}
          aria-controls="branch-form"
          onClick={() => setBranchOpen((open) => !open)}
        >
          Review a branch
        </button>

        {branchOpen && (
        <form
          id="branch-form"
          className="newrun"
          onSubmit={(e) => {
            e.preventDefault();
            start({ repo: form.repo, base: form.base, head: form.head });
          }}
        >
          <h2>Review a branch</h2>
          <label>
            Local repository
            <input required placeholder="/path/to/repo" value={form.repo} onChange={(e) => setForm({ ...form, repo: e.target.value })} />
          </label>
          <div className="row">
            <label>
              Base
              <input value={form.base} onChange={(e) => setForm({ ...form, base: e.target.value })} />
            </label>
            <label>
              Head
              <input value={form.head} onChange={(e) => setForm({ ...form, head: e.target.value })} />
            </label>
          </div>
          <button className="btn btn--block" disabled={starting}>
            Start run
          </button>
          {error && <p className="error">{error}</p>}
        </form>
        )}

        <h2>Runs</h2>
        <ul className="runs">
          {runs.length === 0 && <li className="muted">No runs yet</li>}
          {runs.map((r) => (
            <li key={r.id}>
              <button className={r.id === selected ? "runlink runlink--active" : "runlink"} onClick={() => setSelected(r.id)}>
                <span className={`dot dot--${r.status}`} aria-hidden />
                <span>
                  {r.request.demo ? "Demo" : (r.request.repo ?? "diff").split("/").pop()} · {r.request.head}
                  <small>
                    {new Date(r.created * 1000).toLocaleTimeString()}
                    {r.model && ` · ${r.model}`}
                  </small>
                </span>
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <main className="main">
        {!run && (
          <div className="empty">
            <h2>Prepare a pull request</h2>
            <ol className="steps">
              <li>Run the demo, or review one of your branches.</li>
              <li>Watch the planner, the summary, the tests and the security scan.</li>
              <li>Approve, edit or reject before anything is written.</li>
            </ol>
            <button className="btn btn--primary" disabled={starting} onClick={() => start({ demo: true })}>
              Run the demo
            </button>
          </div>
        )}
        {run && (
          <>
            <header className="runhead">
              <div>
                <h2>
                  {run.request.demo ? "Demo repository" : run.request.repo ?? "Diff"} <span className="muted">{run.request.base}…{run.request.head}</span>
                </h2>
                <p className="runmeta">
                  <code className="runid">{run.id}</code>
                  <button type="button" className="btn btn--ghost btn--small" onClick={() => copyRunId(run.id)}>
                    {copied ? "Copied" : "Copy"}
                  </button>
                  <span className="muted">{connected ? "live" : "reconnecting"}</span>
                  {run.usage?.calls ? <span className="muted">{run.usage.calls} model call{run.usage.calls === 1 ? "" : "s"}</span> : null}
                </p>
                <p className="cli">
                  <code>{cliFor(run)}</code>
                </p>
              </div>
              <div className="runhead__actions">
                {model && (
                  <button
                    type="button"
                    className="modelchip"
                    aria-expanded={modelOpen}
                    aria-controls="model-settings"
                    onClick={() => setModelOpen((open) => !open)}
                  >
                    {run.model || model.name}
                  </button>
                )}
                <span className={`status status--${run.status}`}>{STATUS_LABEL[run.status]}</span>
              </div>
            </header>
            {modelOpen && model && (
              <div id="model-settings" className="panel modelpanel">
                <ModelSettings
                  status={model}
                  onSaved={(next) => {
                    setModel(next);
                    setModelOpen(false);
                  }}
                />
              </div>
            )}
            <RunProgress run={run} />
            {notice && <p className="error">{notice}</p>}
            {fixingRun && (
              <RunFailedPanel
                key={fixingRun.id}
                error={fixingRun.error}
                problem={fixingRun.model_error ?? null}
                status={model}
                onRetry={(next) => retryWith(fixingRun, next)}
              />
            )}
            <AgentLanes run={run} />
            {run.status === "awaiting_review" && run.review && (
              <ReviewPanel key={run.id} payload={run.review} onSubmit={sendReview} />
            )}
            {run.report && <ReportPanel report={run.report} />}
          </>
        )}
      </main>
    </div>
  );
}
