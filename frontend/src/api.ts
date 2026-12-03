import type { ModelProblem, ModelStatus, ReviewDecision, RunSnapshot } from "./types";

export interface RunListItem {
  id: string;
  status: RunSnapshot["status"];
  created: number;
  request: RunSnapshot["request"];
  model?: string;
}

/** An API failure. `problem` is set when the server explains a model failure. */
export class ApiError extends Error {
  readonly problem?: ModelProblem;

  constructor(message: string, problem?: ModelProblem) {
    super(message);
    this.problem = problem;
  }
}

function describe(detail: unknown, fallback: string): ApiError {
  if (typeof detail === "string") return new ApiError(detail);
  if (Array.isArray(detail) && detail[0]?.msg) return new ApiError(String(detail[0].msg).replace(/^Value error, /, ""));
  if (detail && typeof detail === "object" && "message" in detail) {
    const problem = detail as ModelProblem;
    return new ApiError(problem.message, problem);
  }
  return new ApiError(fallback);
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw describe(body.detail, `${res.status} ${res.statusText}`);
  }
  return res.json() as Promise<T>;
}

const post = (url: string, body?: unknown) =>
  fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

export const api = {
  health: () => fetch("/api/health").then((r) => json<{ ok: boolean; version: string; model: string }>(r)),
  listRuns: () => fetch("/api/runs").then((r) => json<RunListItem[]>(r)),
  startRun: (body: { demo?: boolean; repo?: string; base?: string; head?: string }) =>
    post("/api/runs", body).then((r) => json<{ id: string }>(r)),
  retryRun: (id: string) => post(`/api/runs/${id}/retry`).then((r) => json<{ id: string }>(r)),
  model: () => fetch("/api/model").then((r) => json<ModelStatus>(r)),
  /** Tests the provider before switching to it. The key is only sent here, never stored in the browser. */
  setModel: (choice: { provider: string; model?: string; api_key?: string }) =>
    post("/api/model", choice).then((r) => json<ModelStatus>(r)),
  review: (id: string, decision: ReviewDecision) => post(`/api/runs/${id}/review`, decision).then((r) => json<{ ok: boolean }>(r)),
};

export function socketUrl(id: string): string {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${location.host}/ws/runs/${id}`;
}
