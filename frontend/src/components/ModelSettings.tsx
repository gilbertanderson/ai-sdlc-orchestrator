import { useId, useState } from "react";

import { api, ApiError } from "../api";
import type { ModelProblem, ModelStatus } from "../types";
import { StatusIcon } from "./RunProgress";

type Phase = { name: "idle" } | { name: "testing" } | { name: "error"; message: string; problem?: ModelProblem } | { name: "saved"; model: string };

/**
 * Pick a provider and model, and paste a key if the provider needs one.
 * The server tests the choice with a tiny prompt before switching, so a bad key or an
 * empty account is reported here instead of failing the next run. The key is sent once
 * and cleared from the form; the browser never stores it.
 */
export function ModelSettings({
  status,
  onSaved,
  submitLabel = "Test and use",
}: {
  status: ModelStatus;
  onSaved: (status: ModelStatus) => void | Promise<void>;
  submitLabel?: string;
}) {
  const id = useId();
  const [provider, setProvider] = useState(() =>
    status.providers.some((p) => p.id === status.provider) ? status.provider : status.providers[0]?.id ?? "offline",
  );
  const info = status.providers.find((p) => p.id === provider);
  const modelFor = (pid: string) =>
    pid === status.provider && status.model ? status.model : status.providers.find((p) => p.id === pid)?.default_model ?? "";
  const [model, setModel] = useState(() => modelFor(provider));
  const [apiKey, setApiKey] = useState("");
  const [phase, setPhase] = useState<Phase>({ name: "idle" });
  const testing = phase.name === "testing";

  const choose = (pid: string) => {
    setProvider(pid);
    setModel(modelFor(pid));
    setApiKey("");
    setPhase({ name: "idle" });
  };

  const submit = async () => {
    setPhase({ name: "testing" });
    try {
      const next = await api.setModel({ provider, model: model.trim() || undefined, api_key: apiKey.trim() || undefined });
      setApiKey("");
      setPhase({ name: "saved", model: next.name });
      await onSaved(next);
    } catch (e) {
      const err = e as ApiError;
      setPhase({ name: "error", message: err.message, problem: err.problem });
    }
  };

  const keyPlaceholder =
    info?.key_from === "dashboard"
      ? "Saved for this session. Paste a new key to replace it"
      : info?.key_from === "environment"
        ? `Using ${info.key_env}. Paste a key to override it`
        : "Paste your API key";

  return (
    <form
      className="modelform"
      aria-busy={testing}
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <label>
        Provider
        <select value={provider} onChange={(e) => choose(e.target.value)} disabled={testing}>
          {status.providers.map((p) => (
            <option key={p.id} value={p.id}>
              {p.label}
            </option>
          ))}
        </select>
      </label>
      {info?.note && <p className="muted modelform__note">{info.note}</p>}

      {provider !== "offline" && (
        <label>
          Model ID
          <input
            value={model}
            onChange={(e) => setModel(e.target.value)}
            placeholder={info?.default_model}
            autoComplete="off"
            spellCheck={false}
            disabled={testing}
          />
        </label>
      )}

      {info?.needs_key && (
        <>
          <label>
            API key
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={keyPlaceholder}
              required={!info.key_from}
              autoComplete="off"
              spellCheck={false}
              aria-describedby={`${id}-keynote`}
              disabled={testing}
            />
          </label>
          <p id={`${id}-keynote`} className="muted modelform__note">
            Sent only to this FirstPass server, which keeps it in memory until it restarts and uses it only to call{" "}
            {info.label}.{" "}
            {info.key_url && (
              <a href={info.key_url} target="_blank" rel="noreferrer noopener">
                Get a key
              </a>
            )}
          </p>
        </>
      )}

      <button className="btn btn--primary btn--block modelform__submit" disabled={testing}>
        {testing ? (
          <>
            <StatusIcon state="active" size={14} /> Testing the connection…
          </>
        ) : (
          submitLabel
        )}
      </button>

      <p role="status" className="modelform__status">
        {phase.name === "saved" ? `Connected. Now using ${phase.model}.` : ""}
      </p>
      {phase.name === "error" && (
        <div role="alert" className="modelform__error">
          <strong>{phase.problem ? `${phase.problem.provider} didn't work` : "That didn't work"}</strong>
          <span>{phase.message}</span>
          {phase.problem && <span className="muted">{phase.problem.hint}</span>}
        </div>
      )}
    </form>
  );
}

/** Shown in place of the run when it failed because the model couldn't be used. */
export function ModelProblemPanel({
  problem,
  status,
  onFixed,
}: {
  problem: ModelProblem;
  status: ModelStatus | null;
  onFixed: (status: ModelStatus) => Promise<void>;
}) {
  const id = useId();
  return (
    <section className="modelfix" aria-labelledby={`${id}-title`}>
      <h3 id={`${id}-title`}>The run stopped because {problem.provider} couldn't be used</h3>
      <p className="modelfix__message">{problem.message}</p>
      <p className="muted">{problem.hint}</p>
      {status ? (
        <ModelSettings status={status} onSaved={onFixed} submitLabel="Test, switch and retry the run" />
      ) : (
        <p className="muted">Loading model options…</p>
      )}
    </section>
  );
}
