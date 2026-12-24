"""Low-cardinality metrics and optional OTLP spans; never log request bodies."""

from contextvars import ContextVar
from time import perf_counter
from uuid import uuid4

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

request_id = ContextVar("request_id", default="")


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
        status = 500
        try:
            with self.tracer.start_as_current_span("http.request") as span:
                span.set_attribute("request.id", rid)
                span.set_attribute("http.request.method", request.method)
                response = await call_next(request)
                status = response.status_code
                span.set_attribute("http.response.status_code", status)
                response.headers["X-Request-ID"] = rid
                return response
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            self.requests.labels(route, request.method, str(status)).inc()
            self.latency.labels(route).observe(perf_counter() - start)
            request_id.reset(token)

    def render(self):
        return generate_latest(self.registry)

    def close(self):
        self.provider.shutdown()
