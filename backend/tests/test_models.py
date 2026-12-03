"""Choosing a model: other providers, error reporting, and the dashboard's model endpoints."""

import json
import time
from dataclasses import replace

from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from sdlc_orchestrator import llm as llm_mod
from sdlc_orchestrator.config import Settings
from sdlc_orchestrator.llm import (
    ModelError,
    ModelSwitch,
    OfflineLLM,
    OpenAICompatibleLLM,
    as_model_error,
    classify_error,
    make_llm,
    redact,
)
from sdlc_orchestrator.server import create_app

LOCAL = ("127.0.0.1", 50000)


def local_client(app=None):
    """A test client that looks like a browser on this machine talking to localhost."""
    return TestClient(app or create_app(), base_url="http://localhost:8000", client=LOCAL)


def _transport(handler):
    calls = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    return httpx.MockTransport(wrapped), calls


# ---------------------------------------------------------------- OpenAI-style providers


def test_responses_api_request_and_reply():
    reply = {"output": [{"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": '{"agents": ["summarize"]}'}]}]}
    transport, calls = _transport(lambda r: httpx.Response(200, json=reply))
    model = OpenAICompatibleLLM("openai", "https://api.openai.com/v1", "sk-test-0123456789abcdef", "gpt-x", api="responses", transport=transport)
    assert model.run("plan", "SYSTEM", "USER", {}) == {"agents": ["summarize"]}
    req = calls[0]
    assert str(req.url) == "https://api.openai.com/v1/responses"
    assert req.headers["authorization"] == "Bearer sk-test-0123456789abcdef"
    body = json.loads(req.content)
    assert body == {"model": "gpt-x", "instructions": "SYSTEM", "input": [{"role": "user", "content": "USER"}]}
    assert model.name == "openai:gpt-x"


def test_chat_completions_request_retries_bad_json():
    replies = iter(["Sure! Here you go", '```json\n{"ok": true}\n```'])
    transport, calls = _transport(lambda r: httpx.Response(200, json={"choices": [{"message": {"content": next(replies)}}]}))
    model = OpenAICompatibleLLM("google", "https://generativelanguage.googleapis.com/v1beta/openai", "AIzaTEST", "gemini-x", api="chat", transport=transport)
    assert model.run("plan", "SYS", "USER", {}) == {"ok": True}
    assert str(calls[0].url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    second = json.loads(calls[1].content)["messages"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "user"]


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, {"error": {"message": "Incorrect API key provided"}}, "key"),
        (429, {"error": {"message": "You exceeded your current quota, please check your plan and billing details."}}, "billing"),
        (429, {"error": {"message": "Rate limit reached for requests"}}, "rate"),
        (404, {"error": {"message": "The model `gpt-nope` does not exist or you do not have access to it."}}, "model"),
        (403, [{"error": {"message": "Permission denied on resource project"}}], "access"),
        (500, {"error": "upstream exploded"}, "other"),
    ],
)
def test_http_errors_are_classified(status, body, kind):
    transport, _ = _transport(lambda r: httpx.Response(status, json=body))
    model = OpenAICompatibleLLM("xai", "https://api.x.ai/v1", "xai-secret-0123456789abcdef", "grok-x", api="responses", transport=transport)
    switch = ModelSwitch(model)
    with pytest.raises(ModelError) as info:
        switch.run("plan", "s", "u", {})
    assert info.value.kind == kind
    assert info.value.provider == "xai:grok-x"
    assert "xai-secret" not in str(info.value)


# ---------------------------------------------------------------- classifying other SDKs' errors


class _BotoError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(f"An error occurred ({code}) when calling the Converse operation: {message}")
        self.response = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}}


class _AnthropicError(Exception):
    def __init__(self, status, message):
        super().__init__(f"Error code: {status} - {{'error': {{'message': '{message}'}}}}")
        self.status_code = status
        self.body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}


def test_classifies_the_errors_seen_in_ci():
    bedrock = _BotoError("ValidationException", "Error 002: Access to Bedrock models is not allowed for this account")
    assert classify_error(bedrock) == "access"
    credit = _AnthropicError(400, "Your credit balance is too low to access the Anthropic API.")
    err = as_model_error(credit, "anthropic:claude")
    assert err.kind == "billing"
    assert err.message == "Your credit balance is too low to access the Anthropic API."
    assert classify_error(_AnthropicError(401, "invalid x-api-key")) == "key"
    assert classify_error(type("NoCredentialsError", (Exception,), {})("Unable to locate credentials")) == "key"
    assert "AWS" in as_model_error(type("NoCredentialsError", (Exception,), {})("x"), "bedrock:m").hint
    assert classify_error(ValueError("model reply contained no JSON object")) == "reply"
    assert classify_error(type("ConnectError", (Exception,), {})("boom")) == "network"


def test_redact_removes_remembered_keys_and_key_shapes():
    llm_mod.remember_secret("plain-looking-secret-value")
    text = "bad key plain-looking-secret-value and sk-ant-api03-abcdefgh and AKIAABCDEFGHIJKLMNOP"
    assert redact(text) == "bad key [redacted] and [redacted] and [redacted]"


def test_make_llm_needs_a_key(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    with pytest.raises(ModelError) as info:
        make_llm("xai", Settings())
    assert info.value.kind == "key" and "XAI_API_KEY" in info.value.message
    monkeypatch.setenv("XAI_API_KEY", "xai-from-env-0123456789")
    model = make_llm("xai", Settings(), model="grok-test")
    assert isinstance(model, OpenAICompatibleLLM) and model.name == "xai:grok-test"
    assert isinstance(make_llm("offline", Settings()), OfflineLLM)
    with pytest.raises(ValueError):
        make_llm("nope", Settings())


def test_model_errors_from_the_graph_reach_the_caller():
    """LangGraph must not swallow or rewrap the error, or the dashboard can't offer a fix."""
    from sdlc_orchestrator.demo import get_scenario, make_demo_repo
    from sdlc_orchestrator.graph import build_graph

    class Broke:
        name = "anthropic:claude-test"

        def run(self, *a):
            raise _AnthropicError(400, "Your credit balance is too low")

    graph = build_graph(ModelSwitch(Broke()), Settings())
    spec = get_scenario("invoicing")
    repo = make_demo_repo(None, spec.id)
    with pytest.raises(ModelError) as info:
        graph.invoke({"run_id": "t", "repo": str(repo), "base": spec.base, "head": spec.head, "diff": ""}, {"configurable": {"thread_id": "t"}})
    assert info.value.kind == "billing"


# ---------------------------------------------------------------- server


def test_model_status_lists_providers_without_keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-secret-0123456789abcdef")
    with local_client() as client:
        res = client.get("/api/model")
        status = res.json()
        assert status["name"] == "offline-heuristics" and status["provider"] == "offline"
        assert status["source"] == "environment" and status["problem"] is None
        ids = [p["id"] for p in status["providers"]]
        assert ids == ["anthropic", "bedrock", "openai", "xai", "google", "offline"]
        openai = next(p for p in status["providers"] if p["id"] == "openai")
        assert openai["needs_key"] and openai["key_from"] == "environment" and openai["key_env"] == "OPENAI_API_KEY"
        assert "sk-env-secret" not in res.text


def test_set_model_tests_the_key_and_never_returns_it(monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, key, model):
            self.name, self.key = f"xai:{model}", key

        def ping(self):
            if self.key != "xai-good-0123456789abcdef":
                raise llm_mod.ProviderHTTPError(401, f"Incorrect API key provided: {self.key}")

        def run(self, *a):
            return OfflineLLM().run(*a)

    def fake_make(provider, settings, api_key=None, model=None):
        seen["key"] = api_key
        llm_mod.remember_secret(api_key)
        return Fake(api_key, model or "grok-default")

    monkeypatch.setattr("sdlc_orchestrator.server.make_llm", fake_make)
    with local_client() as client:
        bad = client.post("/api/model", json={"provider": "xai", "api_key": "xai-bad-0123456789abcdef"})
        assert bad.status_code == 400
        assert bad.json()["detail"]["kind"] == "key"
        assert "xai-bad" not in bad.text
        assert client.get("/api/model").json()["name"] == "offline-heuristics"  # unchanged

        good = client.post("/api/model", json={"provider": "xai", "model": "grok-test", "api_key": "  xai-good-0123456789abcdef\n"})
        assert good.status_code == 200, good.text
        assert seen["key"] == "xai-good-0123456789abcdef"
        body = good.json()
        assert body["name"] == "xai:grok-test" and body["source"] == "dashboard"
        assert next(p for p in body["providers"] if p["id"] == "xai")["key_from"] == "dashboard"
        assert "xai-good" not in good.text

        # Switching model again reuses the session key without sending it.
        again = client.post("/api/model", json={"provider": "xai", "model": "grok-other"})
        assert again.status_code == 200 and seen["key"] == "xai-good-0123456789abcdef"


def test_set_model_validation_never_echoes_the_key():
    with local_client() as client:
        assert client.post("/api/model", json={"provider": "nope"}).status_code == 400
        spaced = client.post("/api/model", json={"provider": "xai", "api_key": "sk-two words-0123456789"})
        assert spaced.status_code == 422
        assert "sk-two" not in spaced.text and "input" not in spaced.json()["detail"][0]
        curly = client.post("/api/model", json={"provider": "xai", "api_key": "xai-\u201cfancy\u201d-0123456789"})
        assert curly.status_code == 422 and "fancy" not in curly.text
        long = client.post("/api/model", json={"provider": "xai", "api_key": "k" * 600})
        assert long.status_code == 422 and "kkkkkkkk" not in long.text
        bad_model = client.post("/api/model", json={"provider": "offline", "model": "a b"})
        assert bad_model.status_code == 422 and "letters, numbers" in bad_model.json()["detail"][0]["msg"]
        assert client.post("/api/model", json={"provider": "offline", "model": "  "}).status_code == 200


def test_set_model_only_from_this_machine_and_this_site():
    body = {"provider": "offline"}
    with local_client() as client:
        for origin in ("https://evil.example", "http://localhost:3000", "null"):
            assert client.post("/api/model", json=body, headers={"Origin": origin}).status_code == 403, origin
        for origin in ("http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:8000"):
            assert client.post("/api/model", json=body, headers={"Origin": origin}).status_code == 200, origin
        assert client.post("/api/model", json=body).status_code == 200  # curl on this machine
        for header in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
            assert client.post("/api/model", json=body, headers={header: "198.51.100.7"}).status_code == 403, header
        rebinding = client.post("/api/model", json=body, headers={"Host": "evil.example:8000"})
        assert rebinding.status_code == 403
    with TestClient(create_app(), base_url="http://localhost:8000", client=("203.0.113.9", 50000)) as remote:
        assert remote.post("/api/model", json=body).status_code == 403


def test_model_cannot_change_while_a_run_is_running():
    app = create_app()
    run = SimpleNamespace(status="running")
    app.state.manager.runs["x"] = run
    with local_client(app) as client:
        assert client.post("/api/model", json={"provider": "offline"}).status_code == 409
        run.status = "awaiting_review"
        assert client.post("/api/model", json={"provider": "offline"}).status_code == 200


def test_keys_are_only_kept_for_providers_that_use_one():
    app = create_app()
    with local_client(app) as client:
        assert client.post("/api/model", json={"provider": "offline", "api_key": "not-a-real-key-0123456789"}).status_code == 200
    assert app.state.manager.session_keys == {}


def test_server_starts_when_the_configured_model_cannot(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "google")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with local_client() as client:
        status = client.get("/api/model").json()
        assert status["provider"] == "google"
        assert status["problem"]["kind"] == "key"


def _wait(client, run_id, statuses, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        snap = client.get(f"/api/runs/{run_id}").json()
        if snap["status"] in statuses:
            return snap
        time.sleep(0.2)
    raise AssertionError(f"run never reached {statuses}")


def test_failed_run_reports_the_model_problem_and_retries_with_a_new_model(monkeypatch):
    class Broke:
        name = "anthropic:claude-test"

        def run(self, *a):
            raise _AnthropicError(400, "Your credit balance is too low to access the Anthropic API.")

    app = create_app()
    app.state.manager.model.swap(Broke(), "environment")
    with local_client(app) as client:
        run_id = client.post("/api/runs", json={"demo": True, "scenario": "clean"}).json()["id"]
        snap = _wait(client, run_id, {"error", "awaiting_review"})
        assert snap["status"] == "error"
        assert snap["model_error"]["kind"] == "billing"
        assert snap["model_error"]["provider"] == "anthropic:claude-test"
        assert "credit" in snap["model_error"]["hint"]

        assert client.post("/api/model", json={"provider": "offline"}).status_code == 200
        new_id = client.post(f"/api/runs/{run_id}/retry").json()["id"]
        assert new_id != run_id
        retried = _wait(client, new_id, {"error", "awaiting_review"})
        assert retried["status"] == "awaiting_review"
        assert retried["request"]["scenario"] == "clean"
        assert client.post(f"/api/runs/{new_id}/retry").status_code == 409


def test_a_fallback_without_a_key_does_not_stop_a_working_primary(monkeypatch):
    from sdlc_orchestrator.llm import FallbackLLM, UnavailableLLM, get_llm

    monkeypatch.delenv("XAI_API_KEY", raising=False)
    chain = get_llm(replace(Settings(), llm_provider="offline", llm_fallback="xai"))
    assert isinstance(chain, FallbackLLM) and isinstance(chain.fallback, UnavailableLLM)
    assert chain.name == "offline-heuristics"
    with pytest.raises(ModelError):  # the primary itself must be usable unless the server is tolerant
        get_llm(replace(Settings(), llm_provider="xai"))
    tolerant = get_llm(replace(Settings(), llm_provider="xai", llm_fallback="offline"), tolerant=True)
    assert tolerant.name == "offline-heuristics"  # the broken primary is skipped for the fallback


def test_get_llm_still_builds_fallback_chains(monkeypatch):
    from sdlc_orchestrator.llm import FallbackLLM, get_llm

    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-secret-0123456789abcdef")
    chain = get_llm(replace(Settings(), llm_provider="offline", llm_fallback="openai"))
    assert isinstance(chain, FallbackLLM)
    assert chain.fallback.name.startswith("openai:")


# ---------------------------------------------------------------- per-run limits and labels


def test_call_limit_stops_a_run_and_is_counted_per_run():
    calls = []

    class Counting:
        name = "offline-heuristics"

        def run(self, task, system, user, context):
            calls.append(context.get("run_id"))
            return {}

    switch = ModelSwitch(Counting(), max_calls=3)
    for _ in range(3):
        switch.run("plan", "s", "u", {"run_id": "a"})
    with pytest.raises(ModelError) as info:
        switch.run("plan", "s", "u", {"run_id": "a"})
    assert info.value.kind == "limit" and "limit" in info.value.hint
    switch.run("plan", "s", "u", {"run_id": "b"})  # another run has its own budget
    switch.run("plan", "s", "u", {})  # calls with no run (the eval harness) are not limited
    assert switch.usage("a") == {"calls": 3, "chars": 6} and len(calls) == 5


def test_size_limit_refuses_a_huge_prompt_before_calling_the_model():
    called = []

    class Spy:
        name = "x:y"

        def run(self, *a):
            called.append(1)
            return {}

    switch = ModelSwitch(Spy(), max_chars=100)
    switch.run("t", "s" * 10, "u" * 50, {"run_id": "a"})
    with pytest.raises(ModelError, match="characters"):
        switch.run("t", "s" * 10, "u" * 50, {"run_id": "a"})
    assert len(called) == 1


def test_a_run_over_its_limit_fails_with_a_fixable_error_and_the_list_names_the_model(monkeypatch):
    monkeypatch.setenv("MAX_MODEL_CALLS", "1")
    with local_client() as client:
        run_id = client.post("/api/runs", json={"demo": True}).json()["id"]
        snap = _wait(client, run_id, {"error", "awaiting_review"})
        assert snap["status"] == "error" and snap["model_error"]["kind"] == "limit"
        assert snap["model"] == "offline-heuristics" and snap["usage"]["calls"] == 1
        assert client.get("/api/runs").json()[0]["model"] == "offline-heuristics"


def test_default_limits_leave_room_for_a_normal_run():
    with local_client() as client:
        run_id = client.post("/api/runs", json={"demo": True}).json()["id"]
        snap = _wait(client, run_id, {"error", "awaiting_review"})
        assert snap["status"] == "awaiting_review"
        assert 0 < snap["usage"]["calls"] < Settings().max_model_calls // 2


def test_check_command(monkeypatch, capsys):
    from sdlc_orchestrator import cli

    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    assert cli.main(["check"]) == 0
    assert "nothing to check" in capsys.readouterr().out

    class Down:
        name = "xai:grok-4.7"

        def ping(self):
            raise llm_mod.ProviderHTTPError(401, "Incorrect API key provided")

    monkeypatch.setenv("XAI_API_KEY", "xai-test-0123456789abcdef")
    monkeypatch.setattr(llm_mod, "make_llm", lambda p, s, *a, **k: OfflineLLM() if p == "offline" else Down())
    assert cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  xai:grok-4.7 [key] Incorrect API key provided" in out and "xai-test" not in out
    assert cli.main(["check", "--provider", "offline"]) == 0
    assert "ok    offline-heuristics" in capsys.readouterr().out
