"""FastAPI server: starts runs, streams agent events over WebSocket, accepts reviews.

The server runs generated tests on the machine it runs on, so it binds to
127.0.0.1 by default. Do not expose it to a network you do not trust.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.types import Command
from pydantic import BaseModel, Field, field_validator

from . import __version__
from .config import get_settings
from .demo import get_scenario, make_demo_repo
from .graph import build_graph
from .llm import PROVIDERS, ModelError, ModelSwitch, UnavailableLLM, as_model_error, default_model, env_key, get_llm, make_llm

DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")  # the Vite dev server

PING_TIMEOUT_S = 60


class RunRequest(BaseModel):
    repo: str | None = Field(None, description="Path to a local git repository")
    base: str = "main"
    head: str = "HEAD"
    diff: str | None = Field(None, description="A unified diff to review instead of reading the repo")
    demo: bool = Field(False, description="Ignore the other fields and run on a generated sample repo")
    scenario: str = Field("invoicing", description="Which sample repo to generate when demo is set")


class ModelChoice(BaseModel):
    provider: str = Field(..., max_length=32)
    model: str | None = Field(None, max_length=200)
    api_key: str | None = Field(None, max_length=512)

    @field_validator("model")
    @classmethod
    def _clean_model(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        if value and not re.fullmatch(r"[A-Za-z0-9._:/@-]+", value):
            raise ValueError("Model IDs only use letters, numbers and . _ : / @ -")
        return value or None

    @field_validator("api_key")
    @classmethod
    def _clean_key(cls, value: str | None) -> str | None:
        value = (value or "").strip().strip("\"'")
        if not value:
            return None
        if not value.isascii() or any(ch.isspace() or not ch.isprintable() for ch in value):
            raise ValueError("the key has spaces, line breaks or odd characters in it; copy it again from the provider")
        return value


class ReviewRequest(BaseModel):
    decision: str = Field("approve", pattern="^(approve|reject)$")
    title: str | None = None
    note: str = ""
    dismissed: list[str] = []
    include_tests: bool = True
    apply_tests: bool = False


@dataclass
class Run:
    id: str
    request: dict
    status: str = "running"  # running | awaiting_review | done | error
    created: float = field(default_factory=time.time)
    events: list[dict] = field(default_factory=list)
    review_payload: dict | None = None
    report: dict | None = None
    error: str | None = None
    model_error: dict | None = None
    model: str = ""  # which model the run started on, for the run list
    usage: dict = field(default_factory=dict)  # model calls and prompt characters so far
    source: dict = field(default_factory=dict)  # the request as sent, for retries
    subscribers: set[asyncio.Queue] = field(default_factory=set)

    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "request": self.request,
            "status": self.status,
            "created": self.created,
            "events": self.events,
            "review": self.review_payload,
            "report": self.report,
            "error": self.error,
            "model_error": self.model_error,
            "model": self.model,
            "usage": self.usage,
        }


class RunManager:
    def __init__(self):
        self.settings = get_settings()
        # Tolerant, so the server starts even when the model can't be set up and the dashboard can fix it.
        self.model = ModelSwitch(
            get_llm(self.settings, tolerant=True),
            source="environment",
            max_calls=self.settings.max_model_calls,
            max_chars=self.settings.max_input_chars,
        )
        self.graph = build_graph(self.model, self.settings)
        self.runs: dict[str, Run] = {}
        # Keys pasted in the dashboard. Memory only: never written to disk or sent back.
        self.session_keys: dict[str, str] = {}
        self._model_lock = asyncio.Lock()

    async def publish(self, run: Run, message: dict) -> None:
        if message.get("type") == "event":
            run.events.append(message)
        for q in list(run.subscribers):
            q.put_nowait(message)

    async def _status(self, run: Run, status: str) -> None:
        run.status = status
        run.usage = self.model.usage(run.id)
        await self.publish(run, {"type": "status", "status": status, "review": run.review_payload, "report": run.report,
                                 "error": run.error, "model_error": run.model_error})

    async def _drive(self, run: Run, graph_input: Any) -> None:
        cfg = {"configurable": {"thread_id": run.id}}
        try:
            interrupted = False
            async for mode, chunk in self.graph.astream(graph_input, cfg, stream_mode=["custom", "updates"]):
                if mode == "custom":
                    await self.publish(run, chunk)
                elif "__interrupt__" in chunk:
                    interrupted = True
                    run.review_payload = chunk["__interrupt__"][0].value
                elif "finalize" in chunk:
                    run.report = chunk["finalize"]["report"]
            if interrupted:
                await self.publish(run, _event("orchestrator", "review", "Waiting for a human to approve, edit or reject"))
                await self._status(run, "awaiting_review")
            else:
                await self._status(run, "done")
        except ModelError as e:  # the model failed: the dashboard offers to switch model or key and retry
            run.model_error = e.to_dict()
            run.error = str(e)
            await self.publish(run, _event("orchestrator", "error", run.error))
            await self._status(run, "error")
        except Exception as e:  # surface failures to the dashboard instead of dying silently
            run.error = f"{type(e).__name__}: {e}"
            await self.publish(run, _event("orchestrator", "error", run.error))
            await self._status(run, "error")

    async def start(self, req: RunRequest) -> Run:
        data = req.model_dump()
        if req.demo:
            try:
                spec = get_scenario(req.scenario)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
            repo = await asyncio.to_thread(make_demo_repo, None, spec.id)
            data = {"repo": str(repo), "base": spec.base, "head": spec.head, "diff": None, "demo": True, "scenario": spec.id}
        elif not req.diff:
            if not req.repo or not (Path(req.repo) / ".git").exists():
                raise HTTPException(400, "repo must be a path to a local git repository, or send a diff, or set demo")
        run = Run(id=uuid.uuid4().hex[:10], request=data, source=req.model_dump())
        run.model = await asyncio.to_thread(lambda: self.model.name)  # may probe a fallback chain
        self.runs[run.id] = run
        graph_input = {"run_id": run.id, "repo": data.get("repo") or "", "base": data["base"], "head": data["head"], "diff": data.get("diff") or ""}
        asyncio.create_task(self._drive(run, graph_input))
        return run

    async def retry(self, run: Run) -> Run:
        if run.status != "error":
            raise HTTPException(409, f"run is {run.status}; only failed runs can be retried")
        return await self.start(RunRequest(**run.source))

    def model_status(self) -> dict:
        """What the dashboard shows. Reading the name may ping a fallback chain, so call it off the event loop."""
        current = self.model.current
        name = self.model.name
        provider, _, model = name.partition(":")
        providers = []
        for info in PROVIDERS.values():
            key_from = "dashboard" if info.id in self.session_keys else "environment" if info.key_env and env_key(info.id) else None
            providers.append({
                "id": info.id,
                "label": info.label,
                "needs_key": bool(info.key_env),
                "key_env": info.key_env[0] if info.key_env else None,
                "key_from": key_from,
                "default_model": default_model(info.id, self.settings),
                "key_url": info.key_url,
                "note": info.note,
            })
        return {
            "name": name,
            "provider": "offline" if name == "offline-heuristics" else provider,
            "model": model,
            "source": self.model.source,
            "problem": current.error.to_dict() if isinstance(current, UnavailableLLM) else None,
            "providers": providers,
        }

    async def set_model(self, choice: ModelChoice) -> dict:
        """Build the chosen provider, prove it answers, then swap it in. The key stays in memory."""
        if choice.provider not in PROVIDERS:
            raise HTTPException(400, f"Unknown provider {choice.provider!r}")
        label = f"{choice.provider}:{(choice.model or '').strip() or default_model(choice.provider, self.settings)}"
        key = choice.api_key or self.session_keys.get(choice.provider)
        async with self._model_lock:
            # One run should use one model. Wait for running runs to reach review or finish.
            if any(r.status == "running" for r in self.runs.values()):
                raise HTTPException(409, "A run is in progress. Change the model once it reaches review or finishes.")
            try:
                llm = await asyncio.to_thread(make_llm, choice.provider, self.settings, key, choice.model)
                if hasattr(llm, "ping"):
                    await asyncio.wait_for(asyncio.to_thread(llm.ping), PING_TIMEOUT_S)
            except asyncio.TimeoutError:
                raise HTTPException(400, ModelError("network", label, f"No answer within {PING_TIMEOUT_S} seconds.").to_dict()) from None
            except Exception as err:  # noqa: BLE001 - report every failure the same way, without the key
                raise HTTPException(400, as_model_error(err, label).to_dict()) from None
            if choice.api_key and PROVIDERS[choice.provider].key_env:
                self.session_keys[choice.provider] = choice.api_key
            self.model.swap(llm, "dashboard")
        return await asyncio.to_thread(self.model_status)

    async def resume(self, run: Run, review: ReviewRequest) -> None:
        if run.status != "awaiting_review":
            raise HTTPException(409, f"run is {run.status}, not awaiting review")
        await self._status(run, "running")
        asyncio.create_task(self._drive(run, Command(resume=review.model_dump())))


def _event(agent: str, phase: str, message: str) -> dict:
    return {"type": "event", "agent": agent, "phase": phase, "message": message, "data": {}, "ts": time.time()}


def _is_loopback(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost"
    mapped = getattr(addr, "ipv4_mapped", None)
    return addr.is_loopback or bool(mapped and mapped.is_loopback)


def _require_local(request: Request) -> None:
    """Only this machine may change the model, and only from FirstPass's own page.

    The peer must be loopback and no proxy headers may be present (a reverse proxy on
    this machine would make every visitor look local). The Host must be loopback, which
    stops DNS rebinding, and any Origin must be this server or the Vite dev server, which
    stops other websites in the same browser from posting here.
    """
    headers = request.headers
    if not _is_loopback(request.client.host if request.client else "") or any(
        h in headers for h in ("x-forwarded-for", "forwarded", "x-real-ip")
    ):
        raise HTTPException(403, "The model can only be changed from the machine FirstPass runs on")
    host = headers.get("host", "")
    if not _is_loopback(urlsplit(f"//{host}").hostname or ""):
        raise HTTPException(403, "Refusing a request addressed to a non-local host name")
    origin = headers.get("origin")
    if origin and origin not in DEV_ORIGINS and urlsplit(origin).netloc != host:
        raise HTTPException(403, "Refusing a cross-site request")


def create_app(manager: RunManager | None = None) -> FastAPI:
    app = FastAPI(title="FirstPass", version=__version__)
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"], allow_methods=["*"], allow_headers=["*"])
    mgr = manager or RunManager()
    app.state.manager = mgr

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default reply repeats the rejected value, which for the model form is a pasted key.
        return JSONResponse({"detail": [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]}, status_code=422)

    def get_run(run_id: str) -> Run:
        run = mgr.runs.get(run_id)
        if not run:
            raise HTTPException(404, "run not found")
        return run

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True, "version": __version__, "model": await asyncio.to_thread(lambda: mgr.model.name)}

    @app.get("/api/model")
    async def model_status() -> dict:
        return await asyncio.to_thread(mgr.model_status)

    @app.post("/api/model")
    async def set_model(choice: ModelChoice, request: Request) -> dict:
        _require_local(request)
        return await mgr.set_model(choice)

    @app.get("/api/runs")
    async def list_runs() -> list[dict]:
        runs = sorted(mgr.runs.values(), key=lambda r: r.created, reverse=True)
        return [{"id": r.id, "status": r.status, "created": r.created, "request": r.request, "model": r.model} for r in runs]

    @app.post("/api/runs", status_code=201)
    async def create_run(req: RunRequest) -> dict:
        run = await mgr.start(req)
        return {"id": run.id}

    @app.get("/api/runs/{run_id}")
    async def run_detail(run_id: str) -> dict:
        return get_run(run_id).snapshot()

    @app.post("/api/runs/{run_id}/retry", status_code=201)
    async def retry(run_id: str) -> dict:
        run = await mgr.retry(get_run(run_id))
        return {"id": run.id}

    @app.post("/api/runs/{run_id}/review")
    async def review(run_id: str, body: ReviewRequest) -> dict:
        await mgr.resume(get_run(run_id), body)
        return {"ok": True}

    @app.websocket("/ws/runs/{run_id}")
    async def run_socket(ws: WebSocket, run_id: str) -> None:
        await ws.accept()
        run = mgr.runs.get(run_id)
        if not run:
            await ws.close(code=4404)
            return
        q: asyncio.Queue = asyncio.Queue()
        run.subscribers.add(q)
        await ws.send_json({"type": "snapshot", "run": run.snapshot()})

        async def pump() -> None:
            while True:
                await ws.send_json(await q.get())

        sender = asyncio.create_task(pump())
        try:
            while True:
                msg = await ws.receive_json()
                if msg.get("type") == "review":
                    try:
                        await mgr.resume(run, ReviewRequest(**msg.get("review", {})))
                    except HTTPException as e:
                        await ws.send_json({"type": "error", "message": e.detail})
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()
            run.subscribers.discard(q)

    static = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
    if static.exists():
        app.mount("/", StaticFiles(directory=static, html=True), name="dashboard")
    return app

