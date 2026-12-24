"""Equipment support API. Identity and all writes are enforced outside the model."""

import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter, time_ns
from typing import Annotated, Literal

import jwt
from dotenv import load_dotenv
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError

from helpdesk.ai_service import SearchInput, generate_draft, search_references
from helpdesk.body_limit import BodyLimit
from helpdesk.config import Settings
from helpdesk.db_guard import DatabaseGuard
from helpdesk.embeddings import configured as semantic_index
from helpdesk.graph_lab import GraphLab
from helpdesk.jobs import backlog
from helpdesk.memory import REVISION, Device, Kind, MemoryUse, Profile
from helpdesk.observability import Telemetry, auth_mark, instrument_sql
from helpdesk.resources import (
    AdmissionGate,
    CachedStore,
    RedisServices,
    until_disconnect,
)
from helpdesk.store import DomainError, Store

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env", override=False)
bearer = HTTPBearer(auto_error=False)


class Content(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=8000)


class DraftEdit(Content):
    expected_version: int = Field(ge=1, strict=True)


class VersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, strict=True)


class StatusInput(VersionInput):
    note: str = Field(default="", max_length=1200)
    status: Literal["open", "in_progress", "resolved"]


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class DocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=50000)
    doc_id: str | None = Field(default=None, min_length=1, max_length=64)


class GraphInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=8000)


class GraphDecision(VersionInput):
    action: Literal["approve", "reject"]


class AIInput(BaseModel):
    memory: MemoryUse | None = None
    strategy: Literal["single", "multi", "fixed", "guarded"] | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=8000)
    draft_id: str | None = Field(default=None, max_length=64)
    expected_version: int | None = Field(default=None, ge=1, strict=True)


def local_secret(directory: Path) -> str:
    configured = os.getenv("JWT_SECRET")
    if configured:
        if len(configured) < 32:
            raise RuntimeError("JWT_SECRET must contain at least 32 characters")
        return configured
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ".jwt_secret"
    try:
        with open(path, "x", opener=lambda p, f: os.open(p, f, 0o600)) as handle:
            handle.write(secrets.token_urlsafe(48))
    except FileExistsError:
        pass
    return path.read_text().strip()


def create_app(
    database_url: str | None = None,
    *,
    jwt_secret: str | None = None,
    demo_password: str | None = None,
) -> FastAPI:
    settings = Settings.load(database_url, jwt_secret, demo_password)
    data_dir = ROOT / "data" / "private"
    if settings.demo:
        data_dir.mkdir(parents=True, exist_ok=True)
    secret = settings.secret or local_secret(data_dir)
    store = Store(
        settings.database_url or f"sqlite:///{data_dir / 'helpdesk.db'}",
        initialize=settings.demo,
    )
    instrument_sql(store.engine)
    store.semantic = semantic_index()
    if settings.seed:
        store.seed_demo(demo_password or os.getenv("DEMO_PASSWORD", "DemoPass123!"))
    resources = RedisServices(
        settings.redis_url, limit=int(os.getenv("AI_QUOTA", "12"))
    )
    telemetry = Telemetry(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"))
    db_guard = DatabaseGuard(store)
    event.listen(store.engine, "handle_error", db_guard.on_error)
    telemetry.db_open.set_function(lambda: int(db_guard.open))
    graph = (
        GraphLab(os.getenv("GRAPH_CHECKPOINT_PATH", str(data_dir / "graph.sqlite")))
        if settings.demo
        else None
    )
    gate = AdmissionGate(
        capacity=int(os.getenv("AI_CONCURRENCY", "4")),
        per_user=int(os.getenv("AI_PER_USER", "2")),
        queue_size=int(os.getenv("AI_QUEUE_SIZE", "16")),
        wait_timeout=float(os.getenv("AI_QUEUE_TIMEOUT", "5")),
    )
    cluster_capacity = int(os.getenv("AI_CLUSTER_CONCURRENCY", str(gate.capacity)))
    if cluster_capacity < 1:
        raise ValueError("AI_CLUSTER_CONCURRENCY must be positive")
    # Short indexed reads must not wait behind slow, metered generation.
    search_gate = AdmissionGate(
        capacity=int(os.getenv("SEARCH_CONCURRENCY", "8")),
        per_user=int(os.getenv("SEARCH_PER_USER", "2")),
        queue_size=int(os.getenv("SEARCH_QUEUE_SIZE", "48")),
        wait_timeout=float(os.getenv("SEARCH_QUEUE_TIMEOUT", "3")),
        service="SEARCH",
    )
    cached = CachedStore(store, resources)

    @asynccontextmanager
    async def lifespan(_):
        stop = asyncio.Event()
        supervisor = asyncio.create_task(db_guard.watch(stop))
        try:
            yield
        finally:
            stop.set()
            await supervisor
            resources.close()
            if graph:
                graph.close()
            telemetry.close()
            store.engine.dispose()

    application = FastAPI(
        title="Helpdesk Agent",
        version="1.0.0",
        lifespan=lifespan,
        openapi_url="/openapi.json" if settings.demo else None,
    )
    guarded_only = os.getenv("AI_GUARDED_ONLY", "0") == "1"
    strategies = (
        ["guarded"] if guarded_only else ["guarded", "single", "multi", "fixed"]
    )
    application.state.store = store
    application.state.db_guard = db_guard
    application.state.resources = resources
    application.state.gate = gate
    application.state.search_gate = search_gate
    application.add_middleware(BodyLimit)
    application.middleware("http")(telemetry.middleware)

    @application.exception_handler(RequestValidationError)
    async def invalid_input(_: Request, error: RequestValidationError):
        # Validation details include raw input and arbitrary field names.
        return JSONResponse(status_code=422, content={"detail": "INVALID_INPUT"})

    @application.exception_handler(SQLAlchemyError)
    async def store_unavailable(_: Request, error: SQLAlchemyError):
        return JSONResponse(status_code=503, content={"detail": "STORE_UNAVAILABLE"})

    @application.exception_handler(DomainError)
    async def domain_error(_: Request, error: DomainError):
        retry = {
            "LOGIN_THROTTLED": "60",
            "STORE_UNAVAILABLE": "1",
            "AI_QUEUE_FULL": "1",
            "AI_CLUSTER_BUSY": "1",
            "GENERATION_IN_PROGRESS": "1",
            "SEARCH_QUEUE_FULL": "1",
        }.get(error.code)
        return JSONResponse(
            status_code=error.status_code,
            content={"detail": error.code},
            headers={"Retry-After": retry} if retry else None,
        )

    def current_user(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ):
        auth_mark()
        failure = HTTPException(
            401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"}
        )
        if credentials is None:
            raise failure
        try:
            claims = jwt.decode(
                credentials.credentials,
                secret,
                algorithms=["HS256"],
                options={"require": ["exp", "sub", "iat", "ver"]},
                audience="helpdesk-agent",
                issuer="helpdesk-agent",
            )
            db_guard.require(telemetry.db_refused)
            user = store.get_user(claims["sub"], session_version=claims["ver"])
            if user is None:
                raise failure
            auth_mark(done=True)
            request.state.session_version = claims["ver"]
            return user
        except jwt.InvalidTokenError:
            raise failure from None

    User = Annotated[dict, Depends(current_user)]
    Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "helpdesk-agent"}

    @application.get("/readyz", include_in_schema=False)
    def ready():
        if db_guard.open or not store.ready() or not resources.ready():
            return JSONResponse(status_code=503, content={"status": "unavailable"})
        return {"status": "ready"}

    @application.get("/", include_in_schema=False)
    def home():
        built = ROOT / "frontend" / "dist" / "index.html"
        if built.exists():
            return FileResponse(built, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(
            "<!doctype html><title>Helpdesk API</title><h1>Helpdesk API</h1>"
            "<p>Build the web client with npm --prefix frontend run build.</p>"
        )

    @application.get("/api/info")
    def info():
        public = {
            "ai_mode": settings.ai_mode,
            "demo": settings.demo,
            "version": application.version,
        }
        if settings.ai_mode == "langchain":
            public["strategies"] = strategies
        if not settings.demo:
            return public
        return {
            **public,
            "database": store.engine.dialect.name,
            "model": os.getenv("OPENAI_MODEL")
            if os.getenv("AI_MODE") == "langchain"
            else None,
            "redis": resources.client is not None,
            "mq": bool(os.getenv("RABBITMQ_URL")),
            "local_worker": os.getenv("DEMO_WORKER") == "1",
            "strategies": strategies
            if settings.ai_mode == "langchain"
            else ["single", "multi", "fixed"],
        }

    @application.post("/auth/login")
    def login(body: LoginInput, request: Request):
        db_guard.require(telemetry.db_refused)
        name = body.username.strip().lower()
        resources.login_limit(
            name, request.client.host if request.client else "unknown"
        )
        if not settings.demo and not name.isascii():
            raise HTTPException(401, "INVALID_CREDENTIALS")
        auth = store.authenticate(name, body.password, with_version=True)
        if auth is None:
            raise HTTPException(401, "INVALID_CREDENTIALS")
        user, session_version = auth
        now = datetime.now(UTC)
        token = jwt.encode(
            {
                "sub": user["id"],
                "ver": session_version,
                "iat": now,
                "exp": now + timedelta(hours=2),
                "aud": "helpdesk-agent",
                "iss": "helpdesk-agent",
            },
            secret,
            algorithm="HS256",
        )
        return {"access_token": token, "token_type": "bearer", "user": user}

    @application.get("/auth/me")
    def me(user: User):
        return user

    @application.get("/tickets")
    def list_tickets(user: User):
        return store.list_tickets(user["id"])

    @application.get("/tickets/{ticket_id}")
    def get_ticket(ticket_id: str, user: User):
        return store.get_ticket(user["id"], ticket_id)

    @application.get("/tickets/{ticket_id}/timeline")
    def timeline(ticket_id: str, user: User):
        return store.timeline(user["id"], ticket_id)

    @application.get("/api/tickets/summary")
    def summary(user: User):
        return store.ticket_summary(user["id"])

    @application.post("/tickets")
    def create_ticket(body: Content, user: User, key: Key, response: Response):
        ticket, created = store.create_ticket(
            user["id"], body.title, body.description, key
        )
        response.status_code = 201 if created else 200
        return ticket

    @application.patch("/tickets/{ticket_id}")
    def update_ticket(ticket_id: str, body: StatusInput, user: User):
        return store.update_ticket(
            user["id"], ticket_id, body.status, body.expected_version, body.note
        )

    draft_key = Header(
        alias="Idempotency-Key", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
    )

    @application.post("/drafts", status_code=201)
    def create_draft(
        body: Content,
        user: User,
        request: Request,
        response: Response,
        key: Annotated[str | None, draft_key] = None,
    ):
        if key is None:
            return store.create_draft(user["id"], body.title, body.description)
        # Manual and generated drafts share the per-owner receipt space. A
        # different operation or payload must never replay the same request ID.
        operation = store.draft_operation(key, {"manual": body.model_dump()})
        version = request.state.session_version
        try:
            return store.create_draft(
                user["id"],
                body.title,
                body.description,
                operation=operation,
                expected_scope=(user["team_id"], user["role"]),
                session_version=version,
            )
        except DomainError as error:
            if error.code != "GENERATION_ALREADY_SAVED":
                raise
            found = store.generation_receipt(user, version, *operation)
            if not found:
                raise
            response.status_code = 200
            return found["draft"]

    @application.get("/drafts/{draft_id}")
    def get_draft(draft_id: str, user: User):
        return store.get_draft(user["id"], draft_id)

    @application.get("/drafts/{draft_id}/evidence")
    def evidence(draft_id: str, user: User):
        return store.draft_evidence(user["id"], draft_id)

    @application.patch("/drafts/{draft_id}")
    def update_draft(draft_id: str, body: DraftEdit, user: User):
        return store.update_draft(
            user["id"], draft_id, body.title, body.description, body.expected_version
        )

    @application.post("/drafts/{draft_id}/confirm")
    def confirm_draft(
        draft_id: str, body: VersionInput, user: User, key: Key, response: Response
    ):
        ticket, created = store.confirm_draft(
            user["id"], draft_id, body.expected_version, key
        )
        response.status_code = 201 if created else 200
        return ticket

    @application.get("/api/tickets")
    def page_tickets(
        user: User,
        q: str = Query(default="", max_length=100),
        mine: bool = False,
        limit: int = 20,
        cursor: str | None = None,
        status: Literal["open", "in_progress", "resolved"] | None = None,
    ):
        return store.page_tickets(user["id"], limit, cursor, status, mine=mine, q=q)

    @application.get("/api/drafts")
    def page_drafts(
        user: User,
        limit: int = 20,
        cursor: str | None = None,
        status: Literal["editable", "confirmed"] | None = None,
    ):
        return store.page_drafts(user["id"], limit, cursor, status)

    @application.get("/api/manuals")
    def manuals(
        user: User,
        q: str = Query("", max_length=100),
        after: str | None = Query(None, max_length=64),
        limit: int = Query(20, ge=1, le=50),
    ):
        return store.manuals(user["id"], q, after, limit)

    @application.get("/api/manuals/{doc_id}")
    def manual(doc_id: str, user: User):
        return store.manual(user["id"], doc_id)

    @application.get("/documents")
    def documents(user: User):
        return resources.documents(store, user["id"])

    @application.post("/documents/imports", status_code=202)
    def submit_document(body: DocumentInput, user: User):
        return store.submit_document(user["id"], body.title, body.text, body.doc_id)

    @application.get("/documents/{doc_id}/versions")
    def document_versions(doc_id: str, user: User):
        return store.list_document_versions(user["id"], doc_id)

    @application.get("/jobs")
    def list_jobs(user: User):
        return store.list_jobs(user["id"])

    @application.get("/jobs/{job_id}")
    def get_job(job_id: str, user: User):
        return store.get_job(user["id"], job_id)

    demo_routes = APIRouter()

    @demo_routes.post("/labs/graph/runs", status_code=201)
    def graph_start(body: GraphInput, user: User):
        return graph.start(user["id"], body.message)

    @demo_routes.get("/labs/graph/runs/{run_id}")
    def graph_get(run_id: str, user: User):
        return graph.get(user["id"], run_id)

    @demo_routes.post("/labs/graph/runs/{run_id}/resume")
    def graph_resume(run_id: str, body: GraphDecision, user: User):
        return graph.resume(user["id"], run_id, body.model_dump())

    if settings.demo:
        application.include_router(demo_routes)

    @application.get("/metrics", include_in_schema=False)
    def metrics(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ):
        if not settings.demo:
            if not settings.metrics_token:
                raise HTTPException(404, "NOT_FOUND")
            if not credentials or not secrets.compare_digest(
                credentials.credentials.encode(), settings.metrics_token.encode()
            ):
                raise HTTPException(
                    401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"}
                )
        try:
            snapshot = None if db_guard.open else backlog(store)
        except SQLAlchemyError:
            snapshot = None
        return Response(
            telemetry.render(snapshot), media_type="text/plain; version=0.0.4"
        )

    @application.get("/runtime")
    def runtime(user: User):
        if not settings.demo and user["role"] != "agent":
            raise HTTPException(403, "FORBIDDEN")
        return {
            "admission": gate.snapshot(),
            "search_admission": search_gate.snapshot(),
            "scope": "single_process",
            "shared_generation": {
                "capacity": cluster_capacity,
                "per_user": gate.per_user,
            }
            if resources.client is not None
            else None,
            "redis": {
                "enabled": resources.client is not None,
                "hits": resources.hits,
                "misses": resources.misses,
                "errors": resources.errors,
            },
        }

    @application.get("/api/memory")
    def read_memory(user: User, request: Request):
        return store.memory.read(user, request.state.session_version)

    @application.put("/api/memory/profile")
    def save_profile(body: Profile, user: User, request: Request):
        return store.memory.save(user, request.state.session_version, body)

    @application.delete("/api/memory/{kind}")
    def forget(
        kind: Kind,
        user: User,
        request: Request,
        expected_revision: Annotated[str, Query(pattern=REVISION)],
    ):
        return store.memory.clear(
            user, request.state.session_version, kind, expected_revision
        )

    @application.post("/api/memory/repairs")
    def my_repairs(body: Device, user: User, request: Request):
        return store.memory.repairs(user, request.state.session_version, body.device)

    @application.get("/api/ai/receipt")
    @application.get("/api/drafts/receipt")
    def draft_receipt(
        user: User, request: Request, key: Annotated[str, draft_key]
    ):
        previous = store.generation_receipt(user, request.state.session_version, key)
        if previous is None:
            raise HTTPException(404, "DRAFT_RECEIPT_NOT_FOUND")
        return previous

    @application.post("/ai/draft")
    async def ai_draft(
        body: AIInput,
        user: User,
        request: Request,
        key: Annotated[str | None, draft_key] = None,
    ):
        if settings.ai_mode == "off":
            raise HTTPException(503, "AI_DISABLED")
        strategy = body.strategy or (
            "guarded"
            if settings.ai_mode == "langchain" and (guarded_only or not settings.demo)
            else "single"
        )
        if settings.ai_mode == "langchain" and strategy not in strategies:
            raise HTTPException(422, "GUARDED_REQUIRED")
        if (body.draft_id is None) != (body.expected_version is None):
            raise HTTPException(422, "DRAFT_ID_AND_VERSION_REQUIRED_TOGETHER")

        operation = (
            store.draft_operation(key, body.model_dump(mode="json"))
            if key is not None
            else None
        )
        began = perf_counter()

        async def recovered(*, racing=False):
            found = await asyncio.to_thread(
                store.generation_receipt,
                user,
                request.state.session_version,
                *operation,
            )
            if not found:
                return None
            # Another overlapping request can win at commit after local inference.
            # Don't label charges as zero when we didn't observe the losing work.
            calls = None if racing else 0
            return {
                **found,
                "mode": settings.ai_mode,
                "strategy": strategy,
                "answer": "已找回上次保存的草稿。下方显示当前版本，请再次核对。",
                "sources": [],
                "citations": [],
                "blocking_issues": [],
                "memory": None,
                "usage": None,
                "trace": [{"event": "draft_recovered", "overlap": racing}],
                "metrics": {
                    "model_calls": calls,
                    "tool_calls": calls,
                    "elapsed_ms": round(1000 * (perf_counter() - began), 2),
                },
            }

        async def admitted_generation():
            async with (
                gate.enter(user["id"]) as waited,
                resources.generation_slot(
                    user["id"], cluster_capacity, gate.per_user, key
                ),
            ):
                if operation and (result := await recovered()):
                    return result
                await asyncio.to_thread(resources.check_quota, user["id"])
                queued = telemetry.tracer.start_span(
                    "ai.queue", start_time=time_ns() - int(waited * 1e9)
                )
                queued.end()
                telemetry.queue.observe(waited)
                telemetry.active.inc()
                started = perf_counter()
                try:
                    with telemetry.tracer.start_as_current_span(
                        "ai.generate",
                        record_exception=False,
                        set_status_on_exception=False,
                    ):
                        result = await generate_draft(
                            cached,
                            user["id"],
                            body.message,
                            body.draft_id,
                            body.expected_version,
                            strategy=strategy,
                            memory=body.memory,
                            operation=operation,
                            expected_scope=(user["team_id"], user["role"]),
                            session_version=request.state.session_version,
                        )
                    usage = result.get("usage") or {}
                    for kind in ("input_tokens", "output_tokens"):
                        if isinstance(usage.get(kind), int):
                            telemetry.tokens.labels(kind).inc(usage[kind])
                    return result
                finally:
                    telemetry.active.dec()
                    telemetry.inference.labels(settings.ai_mode, strategy).observe(
                        perf_counter() - started
                    )

        try:
            with telemetry.tracer.start_as_current_span(
                "ai.request", record_exception=False, set_status_on_exception=False
            ):
                # Watch the entire admission lifecycle: queued disconnects must
                # release their waiter without ever starting a model request.
                return await until_disconnect(request, admitted_generation())
        except DomainError as error:
            if (
                operation
                and error.code
                in (
                    "GENERATION_ALREADY_SAVED",
                    "MEMORY_CHANGED",
                    "VERSION_CONFLICT",
                    "DRAFT_ALREADY_CONFIRMED",
                )
                and (previous := await recovered(racing=True))
            ):
                return previous
            telemetry.rejected.labels(str(error.status_code)).inc()
            raise
        except asyncio.CancelledError:
            telemetry.rejected.labels("cancelled").inc()
            raise

    @application.post("/api/manuals/search")
    async def manual_search(body: SearchInput, user: User, request: Request):
        async def read():
            async with search_gate.enter(user["id"]):
                return await search_references(cached, user, body.query)

        return await until_disconnect(request, read())

    from fastapi.staticfiles import StaticFiles

    assets = ROOT / "frontend" / "dist" / "assets"
    if assets.exists():
        application.mount("/assets", StaticFiles(directory=assets), name="assets")
    return application


app = create_app()
