"""HTTP app: web API for the dashboard, live event stream, MCP endpoint and static UI."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.routing import Route

from .config import ROOT_DIR, Settings, load_settings
from .mcp_server import create_mcp
from .notify import Notifier
from .pipeline import load_pipeline
from .policy import HarnessError, Member, PermissionDenied, authenticate, mask_secrets
from .store import Store
from .workflow import Engine


class AuthMiddleware:
    """Bearer-token auth. /api uses human tokens, /mcp uses agent tokens."""

    def __init__(self, app, store: Store, pipeline):
        self.app = app
        self.store = store
        self.pipeline = pipeline

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            kind = None
            if path == "/mcp" or path.startswith("/mcp/"):
                kind = "agent"
            elif path.startswith("/api/") and path != "/api/health":
                kind = "human"
            if kind:
                headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
                member = authenticate(self.store, self.pipeline, headers.get("authorization"), kind)
                if member is None:
                    response = JSONResponse({"error": "Missing or invalid token."}, status_code=401,
                                            headers={"WWW-Authenticate": "Bearer"})
                    await response(scope, receive, send)
                    return
                scope.setdefault("state", {})["member"] = member
        await self.app(scope, receive, send)


class Decision(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    comment: str | None = Field(default=None, max_length=2000)


class ChangeRequest(BaseModel):
    text: str = Field(min_length=5, max_length=2000)


class ResumeRequest(BaseModel):
    note: str = Field(default="", max_length=1000)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    pipeline = load_pipeline(settings.pipeline_file)
    store = Store(settings.db_path)
    store.masker = lambda text: mask_secrets(text, settings.secret_values())
    engine = Engine(store, pipeline, settings, Notifier(store, settings.teams_webhook_url, settings.public_url))
    mcp = create_mcp(engine, settings)
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with mcp.session_manager.run():
            yield
        store.close()

    app = FastAPI(title="Build Room", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine
    app.add_middleware(AuthMiddleware, store=store, pipeline=pipeline)

    @app.exception_handler(PermissionDenied)
    async def _denied(_: Request, exc: PermissionDenied):
        return JSONResponse({"error": str(exc)}, status_code=403)

    @app.exception_handler(HarnessError)
    async def _harness_error(_: Request, exc: HarnessError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    def member_of(request: Request) -> Member:
        return request.state.member

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "pipeline": pipeline.name}

    @app.get("/api/me")
    def me(request: Request) -> dict[str, Any]:
        m = member_of(request)
        return {"name": m.name, "role": m.role, "permissions": sorted(m.permissions)}

    @app.get("/api/pipeline")
    def get_pipeline() -> dict[str, Any]:
        return pipeline.model_dump()

    @app.get("/api/runs")
    def list_runs() -> list[dict[str, Any]]:
        return [{k: v for k, v in r.items() if k != "data"} for r in store.list_runs()]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        view = engine.view(run_id)
        view["events"] = store.events_after(0, run_id=run_id, limit=2000)
        return view

    @app.post("/api/approvals/{approval_id}/decision")
    def decide(approval_id: int, body: Decision, request: Request) -> dict[str, Any]:
        return engine.decide(member_of(request), approval_id, body.decision, body.comment)

    @app.post("/api/runs/{run_id}/change-requests")
    def change_request(run_id: str, body: ChangeRequest, request: Request) -> dict[str, Any]:
        return engine.request_change(member_of(request), run_id, body.text)

    @app.post("/api/runs/{run_id}/resume")
    def resume(run_id: str, body: ResumeRequest, request: Request) -> dict[str, Any]:
        return engine.resume(member_of(request), run_id, body.note)

    @app.get("/api/stream")
    async def stream(request: Request, after: int = 0) -> StreamingResponse:
        """Live event stream (Server-Sent Events). The dashboard and Channel read this."""

        async def events():
            last, idle = after, 0
            while not await request.is_disconnected():
                batch = store.events_after(last, limit=200)
                for event in batch:
                    last = event["id"]
                    yield f"id: {event['id']}\ndata: {json.dumps(event)}\n\n"
                if batch:
                    idle = 0
                    continue
                idle += 1
                if idle % 15 == 0:
                    yield ": keepalive\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # MCP endpoint (agents): POST/GET/DELETE /mcp
    mcp_route = next(r for r in mcp_app.routes if isinstance(r, Route) and r.path == "/mcp")
    app.router.routes.append(mcp_route)

    # Dashboard
    app.mount("/", StaticFiles(directory=ROOT_DIR / "ui", html=True), name="ui")
    return app
