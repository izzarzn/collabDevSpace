"""HTTP app: web API for the dashboard, live event stream, MCP endpoint and static UI."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from starlette.routing import Route

from .triage_fallback import TriageFallback
from .broadcast import EVENTS_TOPIC, Broadcaster, TooManyStreams, manifest_topic
from .config import ROOT_DIR, Settings, load_settings
from .llm import llm_from_settings
from .mcp_server import create_mcp
from .metrics import METRICS
from .notify import Notifier
from .pipeline import load_pipeline
from .preview import HEADERS as PREVIEW_HEADERS
from .preview import PreviewNotFound, PreviewServer
from .repo import list_branches
from .policy import (
    EMAIL_PATTERN,
    MIN_PASSWORD_LENGTH,
    AccountExists,
    HarnessError,
    Member,
    PermissionDenied,
    authenticate,
    bearer_token,
    hash_token,
    login,
    mask_secrets,
    sign_up,
)
from .projector import Projector
from .run_store import VIEW_NAMES, RunStore, validate_filename
from .store import Store
from .teams import build_notifications
from .workflow import MAX_ATTACHMENT_BYTES, Engine, current

log = logging.getLogger("buildroom.api")
RUN_ID = re.compile(r"^[a-zA-Z0-9_-]+$")
# Same rule as RepoInput.url, with the host captured for the allow-list.
REPO_URL = re.compile(r"^https://([A-Za-z0-9.-]+)(:\d+)?/[A-Za-z0-9._~/-]+$")
BRANCH_CACHE_SECONDS = 60
MEDIA_TYPES = {".json": "application/json", ".md": "text/markdown"}
JiraKey = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9]{1,15}-\d{1,7}$")]
PUBLIC_API = {"/api/health", "/api/auth/login", "/api/auth/signup", "/api/auth/options"}


class NotFound(HarnessError):
    pass


class LoginThrottle:
    """Blocks an email or client address after repeated failed sign-ins."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 900):
        self.max_failures = max_failures
        self.window = window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque[float]:
        failures = self._failures[key]
        while failures and failures[0] <= now - self.window:
            failures.popleft()
        return failures

    def blocked(self, *keys: str) -> bool:
        now = time.monotonic()
        with self._lock:
            return any(len(self._recent(k, now)) >= self.max_failures for k in keys)

    def failed(self, *keys: str) -> None:
        now = time.monotonic()
        with self._lock:
            for k in keys:
                self._recent(k, now).append(now)

    def succeeded(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._failures.pop(k, None)


class AuthMiddleware:
    """Bearer auth. /api uses human login sessions, /mcp uses agent tokens."""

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
            elif path.startswith("/api/") and path not in PUBLIC_API:
                kind = "human"
            if kind:
                headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
                member = authenticate(self.store, self.pipeline, headers.get("authorization"), kind)
                if member is None:
                    response = JSONResponse({"error": "Sign in again." if kind == "human" else "Missing or invalid token."},
                                            status_code=401, headers={"WWW-Authenticate": "Bearer"})
                    await response(scope, receive, send)
                    return
                scope.setdefault("state", {})["member"] = member
        await self.app(scope, receive, send)


class LoginRequest(BaseModel):
    email: str = Field(max_length=254, pattern=EMAIL_PATTERN)
    password: str = Field(min_length=1, max_length=256)

    @field_validator("email", mode="before")
    @classmethod
    def _normalize(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value


class SignUpRequest(LoginRequest):
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=256)


class Decision(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    comment: str | None = Field(default=None, max_length=2000)


class ChangeRequest(BaseModel):
    text: str = Field(min_length=5, max_length=2000)


class ResumeRequest(BaseModel):
    note: str = Field(default="", max_length=1000)


class ScopeAnswer(BaseModel):
    question_id: str = Field(min_length=1, max_length=20)
    answer: str = Field(min_length=1, max_length=1000)


class ScopeAnswersRequest(BaseModel):
    answers: list[ScopeAnswer] = Field(min_length=1, max_length=5)


class CancelRequest(BaseModel):
    reason: str = Field(default="", max_length=1000)


class RepoInput(BaseModel):
    url: str = Field(pattern=r"^https://[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9._~/-]+$", max_length=300)
    branch: str = Field(default="main", pattern=r"^[A-Za-z0-9._/-]{1,100}$")
    role: Literal["target", "reference"] | None = None

    @field_validator("branch")
    @classmethod
    def _no_dot_segments(cls, value: str) -> str:
        if ".." in value or value.startswith(("/", "-")):
            raise ValueError("invalid branch name")
        return value


class LinkInput(BaseModel):
    url: str = Field(pattern=r"^https://[^\s<>\"']+$", max_length=500)
    title: str = Field(default="", max_length=120)


class StartRunRequest(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    idea: str = Field(min_length=5, max_length=4000)
    repos: list[RepoInput] = Field(min_length=1, max_length=6)
    jira: list[JiraKey] = Field(default_factory=list, max_length=5)
    links: list[LinkInput] = Field(default_factory=list, max_length=10)
    client_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_validator(mode="after")
    def _one_target_first(self) -> StartRunRequest:
        """Exactly one target repo (where the PR is raised), listed first; the rest are read-only references."""
        targets = [r for r in self.repos if r.role == "target"]
        if len(targets) > 1:
            raise ValueError("Choose exactly one target repository.")
        target = targets[0] if targets else self.repos[0]
        others = [r for r in self.repos if r is not target]
        if len({r.url for r in self.repos}) != len(self.repos):
            raise ValueError("Each repository can be attached only once.")
        self.repos = [target.model_copy(update={"role": "target"}),
                      *(r.model_copy(update={"role": "reference"}) for r in others)]
        return self


class AttachmentUpload(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=1, max_length=(MAX_ATTACHMENT_BYTES * 4) // 3 + 8)


class DiscussionPost(BaseModel):
    kind: str = Field(pattern="^(comment|suggestion)$")
    text: str = Field(min_length=1, max_length=2000)


class SuggestionDecision(BaseModel):
    decision: str = Field(pattern="^(in_progress|approved|rejected)$")
    note: str = Field(default="", max_length=1000)


def _run_summary(run: dict[str, Any]) -> dict[str, Any]:
    data = run.get("data") or {}
    items = data.get("discussion", [])
    inputs = data.get("inputs") or {}
    return {
        **{k: v for k, v in run.items() if k != "data"},
        "pull_request_url": (data.get("pull_request") or {}).get("url"),
        "jira": inputs.get("jira", []),
        "attachments": len(inputs.get("files", [])),
        "comments": len(items),
        "open_suggestions": sum(1 for i in items if i.get("status") in ("proposed", "in_progress")),
    }


def _file_response(name: str, text: str, download: bool) -> Response:
    suffix = name[name.rfind("."):] if "." in name else ""
    filename = name.rsplit("/", 1)[-1]  # validated: only [A-Za-z0-9._-]
    return Response(text, media_type=f"{MEDIA_TYPES.get(suffix, 'text/plain')}; charset=utf-8", headers={
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": f'{"attachment" if download else "inline"}; filename="{filename}"',
    })


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    pipeline = load_pipeline(settings.pipeline_file)
    if settings.signup_role not in pipeline.roles:
        raise ValueError(f"BUILDROOM_SIGNUP_ROLE must be one of: {', '.join(pipeline.roles)}")
    store = Store(settings.db_path)
    store.masker = lambda text: mask_secrets(text, settings.secret_values())
    # Teams cards come from TeamsNotifications; the per-gate notifier would post duplicates.
    notifier = Notifier(store, None, settings.public_url)
    engine = Engine(store, pipeline, settings, notifier)
    run_store = RunStore(settings.runs_dir, store, settings.secret_values())
    engine.read_artifact = run_store.read_artifact
    broadcaster = Broadcaster()
    llm = llm_from_settings(settings)
    projector = Projector(run_store, llm, on_render=lambda run_id: broadcaster.publish(manifest_topic(run_id)))
    run_store.subscribe(projector.notify)
    store.add_commit_hook(run_store.mirror)
    store.add_commit_hook(lambda _events: broadcaster.publish(EVENTS_TOPIC))
    fallback = TriageFallback(engine) if pipeline.remediation.triage and pipeline.remediation.fallback_seconds else None
    previews = PreviewServer(settings.workspaces_dir)
    mcp = create_mcp(engine, settings, run_store, previews=previews)
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")
    teams = build_notifications(store, settings)

    def sync_all_runs() -> None:
        """Repair the JSONL mirror after a crash and rebuild missing views."""
        for run in store.list_runs(limit=100_000):
            try:
                full = run_store.needs_sync(run["id"])
                METRICS.incr("startup.full_sync" if full else "startup.quick_pass")
                added = run_store.sync_from_sqlite(run["id"]) if full else 0
                if added or not all(run_store.view_path(run["id"], n).exists() for n in VIEW_NAMES):
                    projector.reproject(run["id"])
            except Exception:
                log.exception("Startup sync failed for %s", run["id"])

    async def teams_loop() -> None:
        while True:
            try:
                await asyncio.to_thread(teams.tick)
            except Exception:
                log.exception("Teams sync failed; will retry.")
            await asyncio.sleep(settings.teams_poll_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        broadcaster.bind(asyncio.get_running_loop())
        await asyncio.to_thread(sync_all_runs)
        task = asyncio.create_task(teams_loop()) if teams else None
        if fallback:
            fallback.start()
        async with mcp.session_manager.run():
            yield
        broadcaster.bind(None)
        if fallback:
            await asyncio.to_thread(fallback.shutdown, 30)
        await asyncio.to_thread(projector.shutdown, 30)
        if llm is not None:  # only after the projector: its synthesis threads still use the client
            llm.close()
        notifier.close()
        if task:
            task.cancel()
            teams.client.close()
        store.close()

    app = FastAPI(title="Build Room", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.run_store = run_store
    app.state.projector = projector
    app.state.broadcaster = broadcaster
    app.state.teams = teams
    app.state.triage_fallback = fallback
    app.add_middleware(AuthMiddleware, store=store, pipeline=pipeline)

    @app.exception_handler(TooManyStreams)
    async def _too_many(_: Request, exc: TooManyStreams):
        return JSONResponse({"error": str(exc)}, status_code=429, headers={"Retry-After": "10"})

    @app.exception_handler(PermissionDenied)
    async def _denied(_: Request, exc: PermissionDenied):
        return JSONResponse({"error": str(exc)}, status_code=403)

    @app.exception_handler(NotFound)
    async def _not_found(_: Request, exc: NotFound):
        return JSONResponse({"error": str(exc)}, status_code=404)

    @app.exception_handler(AccountExists)
    async def _exists(_: Request, exc: AccountExists):
        return JSONResponse({"error": str(exc)}, status_code=409)

    @app.exception_handler(HarnessError)
    async def _harness_error(_: Request, exc: HarnessError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    def member_of(request: Request) -> Member:
        return request.state.member

    def run_for(request: Request, run_id: str, permission: str = "view", action: str = "view build files") -> str:
        if not RUN_ID.match(run_id) or len(run_id) > 100:
            raise HarnessError("Invalid run id.")
        if not store.get_run(run_id):
            raise NotFound(f"Unknown run '{run_id}'.")
        engine._require(member_of(request), permission, action, run_id)
        return run_id

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "pipeline": pipeline.name}

    throttle = LoginThrottle()

    @app.post("/api/auth/login")
    def sign_in(body: LoginRequest, request: Request) -> Response:
        email = body.email
        keys = (f"email:{email}", f"ip:{request.client.host if request.client else '?'}")
        if throttle.blocked(*keys):
            return JSONResponse({"error": "Too many failed sign-ins. Try again in 15 minutes."},
                                status_code=429, headers={"Retry-After": str(throttle.window)})
        result = login(store, email, body.password)
        if result is None:
            throttle.failed(*keys)
            METRICS.incr("auth.login_failed")
            return JSONResponse({"error": "Email or password is incorrect."}, status_code=401)
        throttle.succeeded(*keys)
        token, expires_at, row = result
        return JSONResponse({"token": token, "expires_at": expires_at, "name": row["name"], "role": row["role"]},
                            headers={"Cache-Control": "no-store"})

    signup_throttle = LoginThrottle(max_failures=10, window_seconds=3600)

    @app.get("/api/auth/options")
    def auth_options() -> dict[str, Any]:
        return {"signup_domains": list(settings.signup_domains), "min_password_length": MIN_PASSWORD_LENGTH}

    @app.post("/api/auth/signup", status_code=201)
    def register(body: SignUpRequest, request: Request) -> Response:
        key = f"ip:{request.client.host if request.client else '?'}"
        if signup_throttle.blocked(key):
            return JSONResponse({"error": "Too many sign-ups from this address. Try again later."},
                                status_code=429, headers={"Retry-After": str(signup_throttle.window)})
        signup_throttle.failed(key)
        account = sign_up(store, body.email, body.password, settings.signup_role, settings.signup_domains)
        METRICS.incr("auth.signup")
        return JSONResponse(account, status_code=201, headers={"Cache-Control": "no-store"})

    @app.post("/api/auth/logout", status_code=204)
    def sign_out(request: Request) -> Response:
        token = bearer_token(request.headers.get("authorization"))
        if token:
            store.delete_session(hash_token(token))
        return Response(status_code=204)

    @app.get("/api/me")
    def me(request: Request) -> dict[str, Any]:
        m = member_of(request)
        return {"name": m.name, "role": m.role, "permissions": sorted(m.permissions)}

    @app.get("/api/metrics")
    def metrics(request: Request) -> dict[str, Any]:
        engine._require(member_of(request), "view", "view metrics")
        cache = run_store.cache_stats()
        served = METRICS.counter("feature_context.stage_with_context")
        stages = served + METRICS.counter("feature_context.stage_without_context")
        return {**METRICS.snapshot(), "gauges": {
            "stream_subscribers": broadcaster.subscribers(),
            "projector_tracked_runs": projector.tracked_runs(),
            "event_cache_runs": cache["runs"],
            "event_cache_events": cache["events"],
            # Share of scope/spec/plan/build stages that got a ready feature_context instead of searching the repo.
            "context_reuse_rate": round(served / stages, 3) if stages else None,
        }}

    @app.get("/api/pipeline")
    def get_pipeline() -> dict[str, Any]:
        return pipeline.model_dump()

    @app.get("/api/settings")
    def ui_settings() -> dict[str, Any]:
        return {"teams_channel_url": settings.teams_channel_url, "max_attachment_bytes": MAX_ATTACHMENT_BYTES}

    branch_cache: dict[str, tuple[float, dict[str, Any]]] = {}
    branch_lock = threading.Lock()

    @app.get("/api/repos/branches")
    def repo_branches(url: str, request: Request) -> dict[str, Any]:
        engine._require(member_of(request), "start_run", "list repository branches")
        url = url.strip().removesuffix(".git")
        match = REPO_URL.match(url) if len(url) <= 300 else None
        if not match:
            raise HarnessError("Use the repository's https URL, e.g. https://github.com/org/repo.")
        host = match.group(1).lower()
        if host not in settings.git_hosts:
            raise HarnessError(f"Repositories on {host} are not allowed. Allowed: {', '.join(settings.git_hosts)}.")
        now = time.monotonic()
        with branch_lock:
            hit = branch_cache.get(url)
            if hit and now - hit[0] < BRANCH_CACHE_SECONDS:
                return hit[1]
        result = list_branches(url, settings.git_token)
        with branch_lock:
            branch_cache[url] = (now, result)
            if len(branch_cache) > 200:
                branch_cache.pop(next(iter(branch_cache)))
        return result

    @app.get("/api/runs")
    def list_runs() -> list[dict[str, Any]]:
        return [_run_summary(r) for r in store.list_runs()]

    @app.post("/api/runs", status_code=201)
    def start_run(body: StartRunRequest, request: Request) -> dict[str, Any]:
        primary = body.repos[0]
        inputs = {"repos": [r.model_dump() for r in body.repos], "jira": list(dict.fromkeys(body.jira)),
                  "links": [link.model_dump() for link in body.links]}
        run = engine.start_run(member_of(request), body.title, body.idea, primary.url, primary.branch,
                               client_key=body.client_key, inputs=inputs)
        return _run_summary(run)

    @app.post("/api/runs/{run_id}/attachments", status_code=201)
    def add_attachment(run_id: str, body: AttachmentUpload, request: Request) -> dict[str, Any]:
        run_id = run_for(request, run_id)
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HarnessError("content_base64 is not valid base64.") from None
        return engine.add_attachment(member_of(request), run_id, body.name, content,
                                     lambda name, data: run_store.write_attachment(run_id, name, data))

    @app.get("/api/runs/{run_id}/attachments/{filename}")
    def get_attachment(run_id: str, filename: str, request: Request) -> Response:
        run_id = run_for(request, run_id)
        name = validate_filename(filename)
        data = run_store.read_attachment(run_id, name)
        if data is None:
            raise NotFound(f"Attachment '{name}' not found.")
        return Response(data, media_type="application/octet-stream", headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Content-Disposition": f'attachment; filename="{name}"',
        })

    @app.post("/api/runs/{run_id}/discussion", status_code=201)
    def post_discussion(run_id: str, body: DiscussionPost, request: Request) -> dict[str, Any]:
        run_id = run_for(request, run_id)
        return engine.post_discussion(member_of(request), run_id, body.kind, body.text)

    @app.post("/api/runs/{run_id}/discussion/{item_id}/decision")
    def decide_suggestion(run_id: str, item_id: int, body: SuggestionDecision, request: Request) -> dict[str, Any]:
        run_id = run_for(request, run_id)
        return engine.decide_suggestion(member_of(request), run_id, item_id, body.decision, body.note)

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

    @app.post("/api/runs/{run_id}/clarifications")
    def submit_clarifications(run_id: str, body: ScopeAnswersRequest, request: Request) -> dict[str, Any]:
        run_id = run_for(request, run_id)
        member = member_of(request)
        run = engine.store.get_run(run_id)
        scope = run["data"].get("scope", {})
        open_questions = scope.get("open_questions", [])
        by_id = {q["id"]: q for q in open_questions}
        submitted = [a.model_dump() for a in body.answers]
        if len(submitted) != len(open_questions) or len({a["question_id"] for a in submitted}) != len(submitted):
            raise HarnessError("Answer every open question exactly once.")
        for answer in submitted:
            question = by_id.get(answer["question_id"])
            if question is None:
                raise HarnessError(f"Unknown scope question: {answer["question_id"]}")
            if answer["answer"] not in question.get("options", []):
                raise HarnessError(f"Invalid answer for question: {answer["question_id"]}")
        if run["status"] == "escalated":
            if engine._open_triage(run["data"]):
                raise HarnessError("Feedback is waiting for triage. Resume the build so the triage agent can route "
                                   "it, then answer.")
            engine.resume(member, run_id)
        return engine.record_clarifications(member, run_id, submitted, [])

    @app.post("/api/runs/{run_id}/resume")
    def resume(run_id: str, body: ResumeRequest, request: Request) -> dict[str, Any]:
        return engine.resume(member_of(request), run_id, body.note)

    @app.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str, body: CancelRequest, request: Request) -> dict[str, Any]:
        return engine.cancel(member_of(request), run_id, body.reason)

    @app.post("/api/runs/{run_id}/pause")
    def pause(run_id: str, request: Request) -> dict[str, Any]:
        return engine.pause(member_of(request), run_id)

    @app.post("/api/runs/{run_id}/unpause")
    def unpause(run_id: str, body: ResumeRequest, request: Request) -> dict[str, Any]:
        return engine.unpause(member_of(request), run_id, body.note)

    @app.get("/api/runs/{run_id}/views/{name}")
    def get_view(run_id: str, name: str, request: Request, download: bool = False) -> Response:
        run_id = run_for(request, run_id)
        name = validate_filename(name)
        if name not in VIEW_NAMES:
            raise HarnessError(f"Unknown view. Use one of: {', '.join(VIEW_NAMES)}.")
        text = run_store.read_view(run_id, name)
        if text is None:
            raise NotFound(f"View '{name}' has not been rendered yet.")
        return _file_response(name, text, download)

    @app.get("/api/runs/{run_id}/artifacts/{filename:path}")
    def get_artifact(run_id: str, filename: str, request: Request, download: bool = False) -> Response:
        run_id = run_for(request, run_id)
        name = validate_filename(filename)
        text = run_store.read_artifact(run_id, name)
        if text is None:
            raise NotFound(f"Artifact '{name}' not found.")
        return _file_response(name, text, download)

    @app.get("/api/runs/{run_id}/preview")
    def preview_info(run_id: str, request: Request) -> Response:
        """A short-lived link to the UI built from the checked commit, and the pages it has."""
        run_id = run_for(request, run_id, action="preview the build")
        run = store.get_run(run_id)
        info = previews.info(run, current(run["data"], "checks"))
        return JSONResponse(info, headers={"Cache-Control": "no-store"})

    @app.get("/preview/{token}/{path:path}")
    def preview_file(token: str, path: str) -> Response:
        """Preview files: no bearer token (iframes cannot send one); the link itself is the short-lived grant."""
        try:
            data, media_type = previews.file(token, path)
        except PreviewNotFound as e:
            raise NotFound(str(e)) from None
        return Response(data, media_type=media_type, headers=PREVIEW_HEADERS)

    @app.post("/api/runs/{run_id}/reproject")
    def reproject(run_id: str, request: Request) -> dict[str, Any]:
        run_id = run_for(request, run_id, "resume_run", "rebuild build reports")
        added = run_store.sync_from_sqlite(run_id)
        projector.reproject(run_id)
        flushed = projector.drain(run_id, timeout=30)
        return {"backfilled": added, "flushed": flushed,
                "views": [n for n in VIEW_NAMES if run_store.view_path(run_id, n).exists()]}

    sse_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

    @app.get("/api/runs/{run_id}/stream")
    async def manifest_stream(run_id: str, request: Request) -> StreamingResponse:
        """Server-Sent Events: the current views/ui_manifest.json on connect, then on every change."""
        run_id = await asyncio.to_thread(run_for, request, run_id)
        member = member_of(request).name
        broadcaster.check_capacity(member)

        async def read_manifest() -> str | None:
            try:
                text = await asyncio.to_thread(run_store.read_view, run_id, "ui_manifest.json")
                return json.dumps(json.loads(text)) if text else None
            except (OSError, ValueError):
                return None

        updates = broadcaster.snapshot_stream(manifest_topic(run_id), member, read_manifest, request.is_disconnected)
        return StreamingResponse(updates, media_type="text/event-stream", headers=sse_headers)

    @app.get("/api/stream")
    async def stream(request: Request, after: int = 0) -> StreamingResponse:
        """Live event stream (Server-Sent Events). The dashboard and Channel read this."""
        member = member_of(request).name
        broadcaster.check_capacity(member)

        async def read_after(last: int) -> list[dict[str, Any]]:
            return await asyncio.to_thread(store.events_after, last, None, 200)

        events = broadcaster.event_stream(member, read_after, after, request.is_disconnected, limit=200)
        return StreamingResponse(events, media_type="text/event-stream", headers=sse_headers)

    # MCP endpoint (agents): POST/GET/DELETE /mcp
    mcp_route = next(r for r in mcp_app.routes if isinstance(r, Route) and r.path == "/mcp")
    app.router.routes.append(mcp_route)

    # Dashboard: the Vite build in ui/dist (npm run build in ui/).
    ui_dir = ROOT_DIR / "ui" / "dist"
    if not ui_dir.is_dir():
        log.warning("UI is not built: run 'npm ci && npm run build' in ui/. Serving the API only.")
        return app
    app.mount("/", StaticFiles(directory=ui_dir, html=True), name="ui")
    return app
