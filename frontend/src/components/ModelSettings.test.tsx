import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, vi } from "vitest";

import type { ModelStatus } from "../types";
import { ModelSettings, RunFailedPanel } from "./ModelSettings";

const status: ModelStatus = {
  name: "anthropic:claude-sonnet-5-5",
  provider: "anthropic",
  model: "claude-sonnet-5-5",
  source: "environment",
  problem: null,
  providers: [
    { id: "anthropic", label: "Claude API", needs_key: true, key_env: "ANTHROPIC_API_KEY", key_from: "environment", default_model: "claude-sonnet-5-5", key_url: "https://console.anthropic.com/settings/keys", note: "" },
    { id: "xai", label: "xAI (Grok)", needs_key: true, key_env: "XAI_API_KEY", key_from: null, default_model: "grok-4.7", key_url: "https://console.x.ai", note: "" },
    { id: "offline", label: "Offline heuristics", needs_key: false, key_env: null, key_from: null, default_model: "", key_url: "", note: "No key needed." },
  ],
};

const reply = (body: unknown, ok = true, statusCode = ok ? 200 : 400) =>
  Promise.resolve(new Response(JSON.stringify(body), { status: statusCode, headers: { "Content-Type": "application/json" } }));

afterEach(() => vi.restoreAllMocks());

describe("ModelSettings", () => {
  it("starts on the active provider and uses the environment key unless one is pasted", () => {
    render(<ModelSettings status={status} onSaved={() => {}} />);
    expect(screen.getByLabelText("Provider")).toHaveValue("anthropic");
    expect(screen.getByLabelText("Model ID")).toHaveValue("claude-sonnet-5-5");
    const key = screen.getByLabelText("API key");
    expect(key).toHaveAttribute("type", "password");
    expect(key).toHaveAttribute("autocomplete", "off");
    expect(key).not.toBeRequired();
    expect(key).toHaveAttribute("placeholder", expect.stringContaining("ANTHROPIC_API_KEY"));
  });

  it("asks for a key for a provider without one, and hides key and model for offline", () => {
    render(<ModelSettings status={status} onSaved={() => {}} />);
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "xai" } });
    expect(screen.getByLabelText("Model ID")).toHaveValue("grok-4.7");
    expect(screen.getByLabelText("API key")).toBeRequired();
    expect(screen.getByRole("link", { name: "Get a key" })).toHaveAttribute("href", "https://console.x.ai");
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "offline" } });
    expect(screen.queryByLabelText("API key")).toBeNull();
    expect(screen.queryByLabelText("Model ID")).toBeNull();
    expect(screen.getByText("No key needed.")).toBeInTheDocument();
  });

  it("sends the choice once, clears the key and reports success", async () => {
    const next = { ...status, name: "xai:grok-4.7", provider: "xai", model: "grok-4.7", source: "dashboard" as const };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockReturnValue(reply(next));
    const onSaved = vi.fn();
    render(<ModelSettings status={status} onSaved={onSaved} />);
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "xai" } });
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: " xai-secret " } });
    fireEvent.click(screen.getByRole("button", { name: "Test and use" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(next));
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/model");
    expect(JSON.parse(String(init?.body))).toEqual({ provider: "xai", model: "grok-4.7", api_key: "xai-secret" });
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByRole("status")).toHaveTextContent("Now using xai:grok-4.7");
  });

  it("shows the server's explanation when the test call fails", async () => {
    vi.spyOn(globalThis, "fetch").mockReturnValue(
      reply({ detail: { kind: "billing", provider: "anthropic:claude-sonnet-5-5", message: "Your credit balance is too low", hint: "Add credit." } }, false),
    );
    const onSaved = vi.fn();
    render(<ModelSettings status={status} onSaved={onSaved} />);
    fireEvent.click(screen.getByRole("button", { name: "Test and use" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("anthropic:claude-sonnet-5-5 didn't work");
    expect(alert).toHaveTextContent("Your credit balance is too low");
    expect(alert).toHaveTextContent("Add credit.");
    expect(onSaved).not.toHaveBeenCalled();
  });
});

describe("RunFailedPanel", () => {
  const problem = { kind: "access" as const, provider: "bedrock:us.anthropic.claude-sonnet-4-6", message: "Error 002: Access to Bedrock models is not allowed", hint: "Ask the provider for access." };

  it("explains a model problem, opens the form and retries after switching", async () => {
    vi.spyOn(globalThis, "fetch").mockReturnValue(reply(status));
    const onRetry = vi.fn().mockResolvedValue(undefined);
    render(<RunFailedPanel error="x" problem={problem} status={status} onRetry={onRetry} />);
    expect(screen.getByRole("heading", { name: /bedrock:us\.anthropic\.claude-sonnet-4-6 couldn't be used/ })).toBeInTheDocument();
    expect(screen.getByText(/Error 002/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Test, switch and retry the run" }));
    await waitFor(() => expect(onRetry).toHaveBeenCalledWith(status));
  });

  it("retries any failure with the same model, keeping the form closed", async () => {
    const onRetry = vi.fn().mockResolvedValue(undefined);
    render(<RunFailedPanel error="RuntimeError: git failed" problem={null} status={status} onRetry={onRetry} />);
    expect(screen.getByRole("heading", { name: "The run failed" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Provider")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry with the same model" }));
    await waitFor(() => expect(onRetry).toHaveBeenCalledWith());
    fireEvent.click(screen.getByRole("button", { name: "Retry with another model" }));
    expect(screen.getByLabelText("Provider")).toBeInTheDocument();
  });

  it("shows why a retry couldn't start", async () => {
    const onRetry = vi.fn().mockRejectedValue(new Error("run is running; only failed runs can be retried"));
    render(<RunFailedPanel error="x" problem={{ ...problem, kind: "rate" }} status={status} onRetry={onRetry} />);
    fireEvent.click(screen.getByRole("button", { name: "Retry with the same model" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("only failed runs");
  });
});
