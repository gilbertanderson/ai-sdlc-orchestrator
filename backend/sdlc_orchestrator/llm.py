"""Model access.

Every agent calls `LLM.run(task, system, user, context)` and gets back a dict.
`AnthropicLLM` sends the system and user prompts to the Claude API and `BedrockLLM`
sends them to Claude on AWS Bedrock. `OpenAICompatibleLLM` does the same for GPT, Grok
and Gemini, which all speak OpenAI-style HTTP APIs with their own keys. Each parses the
JSON reply. `OfflineLLM` answers the same tasks with deterministic heuristics over the
structured `context`, so the pipeline, the tests and the demo run without credentials.

Failures from any provider are turned into a `ModelError` with a short, key-free
message and a kind ("key", "billing", "access", ...) so the dashboard can say what
went wrong and let the user pick another model or paste a new key.
"""

from __future__ import annotations

import ast
import json
import os
import re
import textwrap
import threading
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Iterable, Protocol

from .config import Settings


class LLM(Protocol):
    name: str

    def run(self, task: str, system: str, user: str, context: dict[str, Any]) -> dict[str, Any]: ...


def extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model reply, tolerating fences and stray prose."""
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    if start < 0:
        raise ValueError("model reply contained no JSON object")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise ValueError("model reply contained an unterminated JSON object")


class BedrockLLM:
    def __init__(self, settings: Settings, model: str | None = None):
        from langchain_aws import ChatBedrockConverse

        model = model or settings.bedrock_model_id
        self.name = f"bedrock:{model}"
        # Current Claude models reject non-default sampling settings, so none are set.
        self._model = ChatBedrockConverse(
            model=model,
            region_name=settings.aws_region,
            max_tokens=4096,
        )

    def ping(self) -> None:
        self._model.invoke([("human", "Reply with OK.")])

    def run(self, task: str, system: str, user: str, context: dict[str, Any]) -> dict[str, Any]:
        messages = [("system", system), ("human", user)]
        reply = self._model.invoke(messages)
        try:
            return extract_json(_text(reply.content))
        except (ValueError, json.JSONDecodeError):
            messages += [("ai", _text(reply.content)), ("human", "That was not valid JSON. Reply with only the JSON object.")]
            return extract_json(_text(self._model.invoke(messages).content))


class AnthropicLLM:
    """Claude through the Claude API. Uses `api_key`, or ANTHROPIC_API_KEY from the environment."""

    def __init__(self, settings: Settings, client: Any = None, api_key: str | None = None, model: str | None = None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self._client = client
        self._model = model or settings.anthropic_model
        self.name = f"anthropic:{self._model}"

    def ping(self) -> None:
        self._client.messages.create(model=self._model, max_tokens=16, messages=[{"role": "user", "content": "Reply with OK."}])

    def _ask(self, system: str, messages: list[dict[str, str]]) -> str:
        reply = self._client.messages.create(model=self._model, max_tokens=4096, system=system, messages=messages)
        return "".join(getattr(block, "text", "") for block in reply.content if getattr(block, "type", "") == "text")

    def run(self, task: str, system: str, user: str, context: dict[str, Any]) -> dict[str, Any]:
        messages = [{"role": "user", "content": user}]
        text = self._ask(system, messages)
        try:
            return extract_json(text)
        except (ValueError, json.JSONDecodeError):
            messages += [{"role": "assistant", "content": text}, {"role": "user", "content": "That was not valid JSON. Reply with only the JSON object."}]
            return extract_json(self._ask(system, messages))


class ProviderHTTPError(Exception):
    """An error reply from an OpenAI-style API. Carries the status so it can be classified."""

    def __init__(self, status_code: int, message: str):
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code
        self.message = message


class OpenAICompatibleLLM:
    """GPT, Grok or Gemini through an OpenAI-style HTTP API.

    `api` is "responses" for the Responses API (OpenAI, xAI) or "chat" for Chat
    Completions (Gemini's OpenAI-compatible endpoint). No sampling or token settings
    are sent, because reasoning models reject non-default values.
    """

    def __init__(self, provider: str, base_url: str, api_key: str, model: str, api: str = "chat",
                 transport: Any = None, timeout: float = 180.0):
        import httpx

        self.name = f"{provider}:{model}"
        self._model, self._api = model, api
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )

    def ping(self) -> None:
        self._ask("Reply with OK.", [{"role": "user", "content": "Reply with OK."}])

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        reply = self._http.post(path, json=body)
        if reply.status_code >= 400:
            raise ProviderHTTPError(reply.status_code, _http_error_message(reply))
        return reply.json()

    def _ask(self, system: str, messages: list[dict[str, str]]) -> str:
        if self._api == "responses":
            data = self._post("responses", {"model": self._model, "instructions": system, "input": messages})
            if isinstance(data.get("output_text"), str):
                return data["output_text"]
            return "".join(
                part.get("text", "")
                for item in data.get("output", [])
                if item.get("type") == "message"
                for part in item.get("content", [])
                if part.get("type") == "output_text"
            )
        data = self._post("chat/completions", {"model": self._model, "messages": [{"role": "system", "content": system}, *messages]})
        return data["choices"][0]["message"].get("content") or ""

    def run(self, task: str, system: str, user: str, context: dict[str, Any]) -> dict[str, Any]:
        messages = [{"role": "user", "content": user}]
        text = self._ask(system, messages)
        try:
            return extract_json(text)
        except (ValueError, json.JSONDecodeError):
            messages += [{"role": "assistant", "content": text}, {"role": "user", "content": "That was not valid JSON. Reply with only the JSON object."}]
            return extract_json(self._ask(system, messages))


def _http_error_message(reply: Any) -> str:
    try:
        data = reply.json()
    except ValueError:
        return reply.text[:300] or reply.reason_phrase
    if isinstance(data, list) and data:  # Gemini sometimes wraps the error in a list
        data = data[0]
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])
    if isinstance(err, str):
        return err
    return json.dumps(data)[:300]


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content if isinstance(part, dict))


# --------------------------------------------------------------------------- offline


SENSITIVE_PATHS = re.compile(r"(?i)(auth|login|security|crypto|payment|billing|migration|infra|terraform|deploy|\.github/workflows|docker)")


class OfflineLLM:
    """Deterministic stand-in for a model. Good enough to exercise every graph path."""

    name = "offline-heuristics"

    def run(self, task: str, system: str, user: str, context: dict[str, Any]) -> dict[str, Any]:
        return getattr(self, f"_{task}")(context)

    # planner -----------------------------------------------------------------
    def _plan(self, ctx: dict[str, Any]) -> dict[str, Any]:
        files = ctx["files"]
        py_src = [f for f in files if f["language"] == "python" and not f["is_test"] and f["status"] != "deleted"]
        code = [f for f in files if f["is_code"] or f["language"] in {"yaml", "json"}]
        agents, focus = ["summarize"], [f"summarize: {len(files)} files, +{ctx['additions']}/-{ctx['deletions']}"]
        if py_src:
            agents.append("tests")
            focus.append("tests: " + ", ".join(f["path"] for f in py_src[:3]))
        if code:
            agents.append("security")
            focus.append(f"security: {sum(f['additions'] for f in code)} added lines across {len(code)} files")
        skipped = []
        if "tests" not in agents:
            skipped.append("tests (no Python source changes)")
        if "security" not in agents:
            skipped.append("security (no code or config changes)")
        reasoning = f"The diff touches {len(files)} files. Running {', '.join(agents)}."
        if skipped:
            reasoning += " Skipping " + "; ".join(skipped) + "."
        return {"agents": agents, "focus": focus, "reasoning": reasoning}

    # summarizer --------------------------------------------------------------
    def _summarize(self, ctx: dict[str, Any]) -> dict[str, Any]:
        files, commits = ctx["files"], ctx.get("commits", [])
        title = commits[0] if len(commits) == 1 else (
            f"{commits[-1]} (+{len(commits) - 1} more)" if commits else f"Update {len(files)} files"
        )
        changes = []
        for f in files:
            verb = {"added": "Add", "deleted": "Remove", "renamed": "Rename"}.get(f["status"], "Update")
            symbols = ", ".join(f.get("symbols", [])[:4])
            changes.append(f"{verb} `{f['path']}`" + (f" ({symbols})" if symbols else "") + f", +{f['additions']}/-{f['deletions']}")
        total = ctx["additions"] + ctx["deletions"]
        sensitive = [f["path"] for f in files if SENSITIVE_PATHS.search(f["path"])]
        untested = [f["path"] for f in files if f["is_code"] and not f["is_test"]] and not any(f["is_test"] for f in files)
        risk_reasons = []
        if total > 400:
            risk_reasons.append(f"Large change ({total} lines)")
        if sensitive:
            risk_reasons.append("Touches sensitive areas: " + ", ".join(sensitive[:3]))
        if untested:
            risk_reasons.append("Code changed with no test changes in the diff")
        risk = "high" if len(risk_reasons) >= 2 or total > 800 else "medium" if risk_reasons else "low"
        langs = sorted({f["language"] for f in files if f["language"] != "other"})
        summary = (
            f"This PR changes {len(files)} file{'s' if len(files) != 1 else ''}"
            + (f" ({', '.join(langs)})" if langs else "")
            + f" with {ctx['additions']} additions and {ctx['deletions']} deletions."
        )
        if commits:
            summary += " Commits: " + "; ".join(commits[:5]) + "."
        checklist = ["Behavior matches the PR title and description"]
        if any(f["language"] == "python" for f in files):
            checklist.append("New Python functions handle invalid input and empty values")
        if sensitive:
            checklist.append("Changes in sensitive paths have a second reviewer")
        if untested:
            checklist.append("Generated tests are reviewed and committed, or tests are added by hand")
        return {
            "title": title[:72],
            "summary": summary,
            "changes": changes,
            "risk": risk,
            "risk_reasons": risk_reasons or ["Small, contained change"],
            "testing_notes": ["Run the unit test suite", "Exercise the changed code paths locally"],
            "reviewer_checklist": checklist,
            "reasoning": f"Risk is {risk} because: " + ("; ".join(risk_reasons) if risk_reasons else "the change is small and contained") + ".",
        }

    # test writer -------------------------------------------------------------
    def _write_tests(self, ctx: dict[str, Any]) -> dict[str, Any]:
        failing = set(re.findall(r"FAILED \S+::(test_\w+)", ctx.get("previous_output") or ""))
        if ctx.get("previous_code") and failing:
            code = _mark_xfail(ctx["previous_code"], failing)
            return {
                "test_code": code,
                "covers": ctx["functions"],
                "suspected_bugs": sorted(failing),
                "reasoning": (
                    f"{len(failing)} test(s) failed against the documented examples. The expectations come from the "
                    "function's own docstring, so the code is more likely wrong than the test. Marked them xfail so the "
                    "suite passes while the suspected bug stays visible."
                ),
            }
        code, covers, notes = _tests_from_source(ctx["module"], ctx["source"], ctx["functions"])
        return {
            "test_code": code,
            "covers": covers,
            "suspected_bugs": [],
            "reasoning": f"Wrote {notes} for {', '.join(covers) or 'the module'}: assertions from docstring examples where present, plus signature and smoke checks.",
        }

    # security ----------------------------------------------------------------
    def _security_review(self, ctx: dict[str, Any]) -> dict[str, Any]:
        confirmed, false_positives = [], []
        for c in ctx["candidates"]:
            snippet = c["snippet"]
            if c["rule"] == "SEC003" and re.search(r"(?i)(example|dummy|placeholder|changeme|xxx|<.*>)", snippet):
                false_positives.append({"id": c["id"], "explanation": "The value looks like a placeholder, not a real secret."})
                continue
            if c["file"].startswith(("tests/", "test/")) and c["severity"] in {"low", "medium"}:
                false_positives.append({"id": c["id"], "explanation": "Only in test code."})
                continue
            confirmed.append({"id": c["id"], "severity": c["severity"], "explanation": f"{c['title']} on an added line in {c['file']}."})
        return {
            "confirmed": confirmed,
            "false_positives": false_positives,
            "additional": [],
            "reasoning": f"Checked {len(ctx['candidates'])} rule hits: {len(confirmed)} confirmed, {len(false_positives)} dismissed as false positives. The offline model does not look for issues beyond the rules.",
        }


def _mark_xfail(code: str, names: set[str]) -> str:
    out = []
    for line in code.splitlines():
        m = re.match(r"^def (test_\w+)\(", line)
        if m and m.group(1) in names:
            out.append('@pytest.mark.xfail(reason="Fails against the docstring example; likely a bug in the code under test", strict=True)')
        out.append(line)
    return "\n".join(out) + "\n"


def _tests_from_source(module: str, source: str, functions: list[str]) -> tuple[str, list[str], str]:
    tree = ast.parse(source)
    defs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    targets = [name for name in functions if name in defs and not name.startswith("_")] or [
        n for n in defs if not n.startswith("_")
    ]
    alias = PurePosixPath(module.replace(".", "/")).name
    lines = ["import inspect", "", "import pytest", "", f"import {module} as {alias}", ""]
    n_examples = n_smoke = 0
    for name in targets:
        fn = defs[name]
        examples = _doc_examples(ast.get_docstring(fn) or "")
        for i, (expr, expected) in enumerate(examples, 1):
            lines += ["", f"def test_{name}_example_{i}():"]
            if expected.startswith("Traceback") or re.match(r"^\w+Error", expected):
                exc = re.search(r"(\w+(?:Error|Exception))", expected.splitlines()[-1])
                lines.append(f"    with pytest.raises({exc.group(1) if exc else 'Exception'}):")
                lines.append(f"        {alias}.{expr}")
            else:
                lines.append(f"    assert {alias}.{expr} == {expected}")
            n_examples += 1
        params = [a.arg for a in fn.args.args]
        lines += [
            "",
            f"def test_{name}_signature():",
            f"    assert callable({alias}.{name})",
            f"    assert list(inspect.signature({alias}.{name}).parameters) == {params!r}",
        ]
        n_smoke += 1
    note = f"{n_examples} example-based test(s) and {n_smoke} signature check(s)"
    return textwrap.dedent("\n".join(lines)).strip() + "\n", targets, note


def _doc_examples(doc: str) -> list[tuple[str, str]]:
    examples, lines, i = [], doc.splitlines(), 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith(">>> "):
            expr = line[4:]
            expected = []
            i += 1
            while i < len(lines) and lines[i].strip() and not lines[i].strip().startswith(">>>"):
                expected.append(lines[i].strip())
                i += 1
            if expected:
                examples.append((expr, "\n".join(expected) if expected[0].startswith("Traceback") else expected[0]))
            continue
        i += 1
    return examples


class FallbackLLM:
    """Uses `primary` and switches to `fallback` for good if `primary` fails.

    The first time the name is read (when a run starts) it sends a tiny test prompt,
    so a provider that is down is skipped before any agent runs and the run's model
    name stays true from the first event to the last.
    """

    def __init__(self, primary: Any, fallback: Any, log: Any = print):
        self.primary, self.fallback, self._log = primary, fallback, log
        self._active: Any = None

    def _switch(self, err: Exception) -> None:
        self._log(redact(f"{self.primary.name} failed ({type(err).__name__}: {err}); using {self.fallback.name}"))
        self._active = self.fallback

    @property
    def active(self) -> Any:
        if self._active is None:
            self._active = self.primary
            try:
                if hasattr(self.primary, "ping"):
                    self.primary.ping()
            except Exception as err:  # noqa: BLE001 - any failure means use the fallback
                self._switch(err)
        return self._active

    @property
    def name(self) -> str:
        return self.active.name

    def run(self, task: str, system: str, user: str, context: dict[str, Any]) -> dict[str, Any]:
        llm = self.active
        if llm is self.fallback:
            return llm.run(task, system, user, context)
        try:
            return llm.run(task, system, user, context)
        except Exception as err:  # noqa: BLE001
            self._switch(err)
            return self.fallback.run(task, system, user, context)


# --------------------------------------------------------------------------- providers


@dataclass(frozen=True)
class ProviderInfo:
    id: str
    label: str
    key_env: tuple[str, ...] = ()  # environment variables that can hold the key, first one wins
    key_url: str = ""  # where to create a key
    base_url: str = ""  # OpenAI-style providers only
    api: str = ""  # "responses" or "chat", OpenAI-style providers only
    note: str = ""


PROVIDERS: dict[str, ProviderInfo] = {
    p.id: p
    for p in (
        ProviderInfo("anthropic", "Claude API", ("ANTHROPIC_API_KEY",), "https://console.anthropic.com/settings/keys"),
        ProviderInfo("bedrock", "Claude on Amazon Bedrock", note="Uses the AWS credentials on this machine, no key needed here."),
        ProviderInfo("openai", "OpenAI (GPT)", ("OPENAI_API_KEY",), "https://platform.openai.com/api-keys",
                     "https://api.openai.com/v1", "responses"),
        ProviderInfo("xai", "xAI (Grok)", ("XAI_API_KEY",), "https://console.x.ai", "https://api.x.ai/v1", "responses"),
        ProviderInfo("google", "Google (Gemini)", ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "https://aistudio.google.com/apikey",
                     "https://generativelanguage.googleapis.com/v1beta/openai", "chat"),
        ProviderInfo("offline", "Offline heuristics", note="Rule-based stand-in that needs no model or key. Good for trying the flow."),
    )
}


def default_model(provider: str, settings: Settings) -> str:
    return {
        "anthropic": settings.anthropic_model,
        "bedrock": settings.bedrock_model_id,
        "openai": settings.openai_model,
        "xai": settings.xai_model,
        "google": settings.gemini_model,
    }.get(provider, "")


def env_key(provider: str) -> str | None:
    for var in PROVIDERS[provider].key_env:
        if os.getenv(var):
            return os.getenv(var)
    return None


def make_llm(provider: str, settings: Settings, api_key: str | None = None, model: str | None = None) -> LLM:
    """Build one provider's client. `api_key` and `model` override the environment."""
    info = PROVIDERS.get(provider)
    if info is None:
        raise ValueError(f"Unknown provider {provider!r}; use one of {', '.join(PROVIDERS)}")
    model = (model or "").strip() or default_model(provider, settings)
    if info.key_env:
        api_key = api_key or env_key(provider)
        if not api_key:
            raise ModelError("key", f"{provider}:{model}", f"No API key. Set {info.key_env[0]} or paste a key in the dashboard.")
        remember_secret(api_key)
    if provider == "anthropic":
        return AnthropicLLM(settings, api_key=api_key, model=model)
    if provider == "bedrock":
        return BedrockLLM(settings, model=model)
    if provider == "offline":
        return OfflineLLM()
    return OpenAICompatibleLLM(provider, info.base_url, api_key, model, api=info.api)


def _build(name: str, settings: Settings, tolerant: bool) -> Any:
    try:
        return make_llm(name, settings)
    except Exception as err:  # noqa: BLE001
        if not tolerant:
            raise
        return UnavailableLLM(as_model_error(err, f"{name}:{default_model(name, settings)}"))


def get_llm(settings: Settings, tolerant: bool = False) -> Any:
    """The configured model, with its fallback if one is set.

    A provider that can't be set up (no key, say) raises, unless `tolerant` is set, in
    which case it becomes a model that reports the problem when used. The server is
    tolerant so it can start and let the dashboard fix the model. A fallback that can't
    be set up never stops a working primary.
    """
    primary = _build(settings.llm_provider, settings, tolerant)
    if settings.llm_fallback and settings.llm_fallback != settings.llm_provider:
        return FallbackLLM(primary, _build(settings.llm_fallback, settings, True))
    return primary


# --------------------------------------------------------------------------- errors

_KNOWN_SECRETS: set[str] = set()
_SECRET_SHAPES = re.compile(
    r"sk-ant-[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{16,}|xai-[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z_\-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}"
)


def remember_secret(value: str) -> None:
    """Note a key so `redact` strips it from any message, whatever its shape."""
    if value and len(value) >= 8:
        _KNOWN_SECRETS.add(value)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    for secret in (*_KNOWN_SECRETS, *secrets):
        if secret and len(secret) >= 8:
            text = text.replace(secret, "[redacted]")
    return _SECRET_SHAPES.sub("[redacted]", text)


_HINTS = {
    "key": "The provider rejected the key, or no key is set. Paste a working key, or pick another model.",
    "billing": "The account behind this key is out of credit or over its spending limit. Add credit with the provider, or pick another model.",
    "access": "This account isn't allowed to use this model yet. Ask the provider for access, or pick another model.",
    "model": "The provider doesn't recognize this model ID. Check the name, or pick another model.",
    "rate": "The provider is rate limiting this key. Wait a minute and retry, or pick another model.",
    "reply": "The model answered, but not in the JSON format FirstPass needs. Retry, or pick another model.",
    "network": "FirstPass couldn't reach the provider. Check the connection and retry.",
    "limit": "The run hit its model-use limit, which exists to stop a loop or a huge diff from running up a bill. Retry, or raise MAX_MODEL_CALLS or MAX_INPUT_CHARS.",
    "other": "The model call failed. Retry, or pick another model.",
}


class ModelError(Exception):
    """A provider failure, described without secrets, that the user can act on."""

    def __init__(self, kind: str, provider: str, message: str):
        self.kind, self.provider, self.message = kind, provider, redact(message)
        super().__init__(f"{provider}: {self.message}")

    @property
    def hint(self) -> str:
        if self.kind == "key" and self.provider.startswith("bedrock"):
            return "FirstPass couldn't find working AWS credentials on this machine. Sign in with the AWS CLI, or pick another model."
        return _HINTS.get(self.kind, _HINTS["other"])

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "provider": self.provider, "message": self.message, "hint": self.hint}


_NETWORK_ERRORS = {
    "ConnectError", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout", "APIConnectionError",
    "APITimeoutError", "EndpointConnectionError", "ConnectTimeoutError", "ReadTimeoutError", "ConnectionClosedError",
}


def classify_error(err: BaseException) -> str:
    if isinstance(err, ModelError):
        return err.kind
    name = type(err).__name__
    text = _error_text(err).lower()
    status = getattr(err, "status_code", None)
    if status is None and isinstance(getattr(err, "response", None), dict):
        status = err.response.get("ResponseMetadata", {}).get("HTTPStatusCode")  # botocore ClientError
    if name in _NETWORK_ERRORS or isinstance(err, (TimeoutError, ConnectionError)):
        return "network"
    if isinstance(err, json.JSONDecodeError) or (isinstance(err, ValueError) and "json" in text):
        return "reply"
    if name in {"NoCredentialsError", "PartialCredentialsError", "CredentialRetrievalError"}:
        return "key"
    if status == 402 or any(w in text for w in ("credit balance", "billing", "insufficient_quota", "exceeded your current quota", "payment", "spending limit", "spend limit")):
        return "billing"
    if status == 401 or any(w in text for w in ("api key", "api_key", "x-api-key", "authentication", "unauthorized", "security token", "expired token", "invalid token")):
        return "key"
    if status == 403 or any(w in text for w in ("access denied", "accessdenied", "not allowed", "permission", "use case", "model access", "not authorized")):
        return "access"
    if status == 404 or any(w in text for w in ("not found", "does not exist", "invalid model", "unknown model")):
        return "model"
    if status == 429 or any(w in text for w in ("rate limit", "throttl", "too many requests")):
        return "rate"
    return "other"


def _error_text(err: BaseException) -> str:
    """The provider's own message where the SDK exposes it, else the exception text."""
    body = getattr(err, "body", None)  # anthropic SDK
    if isinstance(body, dict) and isinstance(body.get("error"), dict) and body["error"].get("message"):
        return str(body["error"]["message"])
    response = getattr(err, "response", None)  # botocore
    if isinstance(response, dict) and response.get("Error", {}).get("Message"):
        return f"{response['Error'].get('Code', '')}: {response['Error']['Message']}".strip(": ")
    if isinstance(err, ProviderHTTPError):
        return err.message
    return str(err) or type(err).__name__


def as_model_error(err: BaseException, provider: str) -> ModelError:
    if isinstance(err, ModelError):
        return err
    message = " ".join(_error_text(err).split())
    if len(message) > 400:
        message = message[:399] + "…"
    return ModelError(classify_error(err), provider, message)


class UnavailableLLM:
    """Stands in for a provider that couldn't be set up, so the server still starts."""

    def __init__(self, error: ModelError):
        self.error = error
        self.name = error.provider

    def ping(self) -> None:
        raise self.error

    def run(self, task: str, system: str, user: str, context: dict[str, Any]) -> dict[str, Any]:
        raise self.error


class ModelSwitch:
    """The model every agent calls.

    The dashboard can swap what is behind it while the compiled graph, and the
    checkpoints of runs paused for review, stay the same. Any failure comes out as
    a `ModelError`.
    """

    def __init__(self, llm: Any, source: str = "environment", max_calls: int = 0, max_chars: int = 0):
        self._llm, self.source = llm, source
        self.max_calls, self.max_chars = max_calls, max_chars
        self._usage: dict[str, list[int]] = {}  # run id -> [calls, prompt characters]
        self._lock = threading.Lock()

    def usage(self, run_id: str) -> dict[str, int]:
        calls, chars = self._usage.get(run_id, [0, 0])
        return {"calls": calls, "chars": chars}

    def _charge(self, run_id: str | None, system: str, user: str) -> None:
        """Count a call against its run and refuse it once the run is over its limits."""
        if not run_id:
            return
        with self._lock:
            if len(self._usage) > 500:  # old runs are long finished; keep memory bounded
                for old in list(self._usage)[:250]:
                    del self._usage[old]
            used = self._usage.setdefault(run_id, [0, 0])
            size = len(system) + len(user)
            if self.max_calls and used[0] >= self.max_calls:
                raise ModelError("limit", self._llm.name, f"This run already made {used[0]} model calls, its limit.")
            if self.max_chars and used[1] + size > self.max_chars:
                raise ModelError("limit", self._llm.name, f"This run would send more than {self.max_chars:,} characters of prompts to the model, its limit.")
            used[0] += 1
            used[1] += size

    @property
    def current(self) -> Any:
        return self._llm

    @property
    def name(self) -> str:
        return self._llm.name

    def swap(self, llm: Any, source: str) -> None:
        self._llm, self.source = llm, source

    def run(self, task: str, system: str, user: str, context: dict[str, Any]) -> dict[str, Any]:
        llm = self._llm
        self._charge(context.get("run_id"), system, user)
        try:
            return llm.run(task, system, user, context)
        except ModelError:
            raise
        except Exception as err:  # noqa: BLE001 - every provider failure is reported the same way
            raise as_model_error(err, getattr(llm, "name", "model")) from err

