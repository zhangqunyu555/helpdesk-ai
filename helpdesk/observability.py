"""Low-cardinality metrics and optional OTLP spans; never log request bodies."""

import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter
from uuid import uuid4

from fastapi.responses import JSONResponse
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from sqlalchemy import event

http_log = logging.getLogger("helpdesk.http")
if not http_log.hasHandlers():
    http_log.addHandler(logging.StreamHandler())
    http_log.setLevel(logging.INFO)

request_id = ContextVar("request_id", default="")


@dataclass
class Phases:
    start: float
    before_auth_ms: float | None = None
    auth_end_ms: float | None = None
    sql: list[float] = field(default_factory=list)

    def timings(self):
        result = {
            "sql_calls": len(self.sql),
            "sql_ms": round(sum(self.sql), 2),
            "max_sql_ms": round(max(self.sql, default=0), 2),
        }
        for key in ("before_auth_ms", "auth_end_ms"):
            value = getattr(self, key)
            if value is not None:
                result[key] = round(value, 2)
        return result


_phases: ContextVar[Phases | None] = ContextVar("helpdesk.request.phases", default=None)


def auth_mark(*, done=False):
    phases = _phases.get()
    if phases is not None:
        ms = (perf_counter() - phases.start) * 1000
        if done:
            phases.auth_end_ms = ms
        else:
            phases.before_auth_ms = ms


def instrument_sql(engine):
    """Count completed driver calls without retaining statement text or bind values."""

    @event.listens_for(engine, "before_cursor_execute")
    def before(_conn, _cursor, _stmt, _params, context, _many):
        context._helpdesk_start = perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def after(_conn, _cursor, _stmt, _params, context, _many):
        phases = _phases.get()
        if phases is not None:
            phases.sql.append((perf_counter() - context._helpdesk_start) * 1000)


class Telemetry:
    def __init__(self, endpoint=None):
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "helpdesk_http_requests_total",
            "HTTP completed requests",
            ["route", "method", "status"],
            registry=self.registry,
        )
        self.latency = Histogram(
            "helpdesk_http_duration_seconds",
            "End-to-end HTTP latency",
            ["route"],
            registry=self.registry,
        )
        self.queue = Histogram(
            "helpdesk_ai_queue_seconds",
            "Admission waiting duration",
            registry=self.registry,
        )
        self.inference = Histogram(
            "helpdesk_ai_generation_seconds",
            "Model and read tools duration",
            ["mode", "strategy"],
            registry=self.registry,
        )
        self.active = Gauge(
            "helpdesk_ai_active", "Active generations", registry=self.registry
        )
        self.rejected = Counter(
            "helpdesk_ai_failures_total",
            "AI errors and cancellation",
            ["reason"],
            registry=self.registry,
        )
        self.tokens = Counter(
            "helpdesk_ai_tokens_total",
            "Reported token usage only",
            ["kind"],
            registry=self.registry,
        )
        self.db_open = Gauge(
            "helpdesk_db_circuit_open",
            "SQL unavailable pending a successful connection and readiness probe",
            registry=self.registry,
        )
        self.db_refused = Counter(
            "helpdesk_db_refused_total",
            "Requests refused at login or authentication during SQL outages",
            registry=self.registry,
        )
        self.snapshot_up = Gauge(
            "helpdesk_import_snapshot_up",
            "SQL snapshot available",
            registry=self.registry,
        )
        self.job_total = Gauge(
            "helpdesk_import_jobs",
            "Jobs by current state",
            ["status"],
            registry=self.registry,
        )
        self.unpublished = Gauge(
            "helpdesk_import_unpublished",
            "Outbox records awaiting publication",
            registry=self.registry,
        )
        self.oldest = Gauge(
            "helpdesk_import_oldest_queued_seconds",
            "Age of oldest queued job",
            registry=self.registry,
        )
        self.provider = TracerProvider(
            resource=Resource.create({"service.name": "helpdesk-agent"})
        )
        if endpoint:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )

            self.provider.add_span_processor(
                BatchSpanProcessor(
                    OTLPSpanExporter(
                        endpoint=endpoint.rstrip("/") + "/v1/traces", timeout=2
                    )
                )
            )
        self.tracer = self.provider.get_tracer("helpdesk")

    async def middleware(self, request, call_next):
        rid = uuid4().hex
        token = request_id.set(rid)
        start = perf_counter()
        phases = Phases(start)
        phases_token = _phases.set(phases)
        status = 500
        method = (
            request.method
            if request.method
            in {"GET", "HEAD", "POST", "PUT", "PATCH", "OPTIONS", "DELETE"}
            else "OTHER"
        )
        error_class = None
        try:
            with self.tracer.start_as_current_span(
                "http.request", record_exception=False, set_status_on_exception=False
            ) as span:
                span.set_attribute("request.id", rid)
                span.set_attribute("http.request.method", method)
                try:
                    response = await call_next(request)
                except Exception as exc:  # noqa: BLE001 - sanitize at the HTTP boundary
                    # Avoid dumping request data, upstream bodies or SQL into traces.
                    error_class = type(exc).__name__
                    response = JSONResponse(
                        status_code=500, content={"detail": "INTERNAL_ERROR"}
                    )
                status = response.status_code
                span.set_attribute("http.response.status_code", status)
                response.headers["X-Request-ID"] = rid
                response.headers["X-Content-Type-Options"] = "nosniff"
                response.headers["Referrer-Policy"] = "no-referrer"
                response.headers["X-Frame-Options"] = "DENY"
                if request.url.path == "/":
                    response.headers["Content-Security-Policy"] = (
                        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                        "object-src 'none'; form-action 'self'; img-src 'self' data:"
                    )
                elif not request.url.path.startswith("/assets/"):
                    response.headers["Cache-Control"] = "no-store"
                return response
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            seconds = perf_counter() - start
            self.requests.labels(route, method, str(status)).inc()
            self.latency.labels(route).observe(seconds)
            request_id.reset(token)
            _phases.reset(phases_token)
            if status >= 400 or route not in ("/health", "/readyz", "/metrics"):
                http_log.log(
                    logging.ERROR if status >= 500 else logging.INFO,
                    json.dumps(
                        {
                            "request_id": rid,
                            "route": route,
                            "method": method,
                            "status": status,
                            "duration_ms": round(seconds * 1000, 2),
                            "error_class": error_class,
                            **phases.timings(),
                        },
                        separators=(",", ":"),
                    ),
                )

    def render(self, backlog=None):
        self.snapshot_up.set(0 if backlog is None else 1)
        for status in ("queued", "failed"):
            self.job_total.labels(status).set(
                float("nan") if backlog is None else backlog[status]
            )
        self.unpublished.set(
            float("nan") if backlog is None else backlog["unpublished"]
        )
        self.oldest.set(float("nan") if backlog is None else backlog["oldest"])
        return generate_latest(self.registry)

    def close(self):
        self.provider.shutdown()
