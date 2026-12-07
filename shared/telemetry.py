"""OpenTelemetry distributed tracing & in-process span recorder (Pillar 1: Observability).

This module wires real OpenTelemetry spans across the Coordinator and all isolated
microservices using W3C `traceparent` HTTP headers. Every span is also captured by
`InMemorySpanRecorder` so the UI and `/api/runs/{run_id}/trace` endpoint work even
without running Jaeger, while exporting real OTLP traces to Jaeger when
`OTEL_EXPORTER_OTLP_ENDPOINT` is configured.

Learn more in the educational guide:
  docs/01-observability.md
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import threading
from collections import deque
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import Decision, ParentBased, Sampler, SamplingResult
from opentelemetry.trace import SpanKind, StatusCode


class InMemorySpanRecorder(SpanProcessor):
    """Thread-safe ring buffer capturing finished OTel spans for immediate inspection."""

    def __init__(self, service_name: str, max_spans: int = 2000) -> None:
        self.service_name = service_name
        self._spans: deque[dict[str, Any]] = deque(maxlen=max_spans)
        self._lock = threading.Lock()

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        return None

    def on_end(self, span: ReadableSpan) -> None:
        ctx = span.get_span_context()
        parent = span.parent
        start_ns = span.start_time or 0
        end_ns = span.end_time or start_ns
        duration_ms = round((end_ns - start_ns) / 1_000_000.0, 2)
        attrs = (
            {k: list(v) if isinstance(v, tuple) else v for k, v in span.attributes.items()}
            if span.attributes
            else {}
        )
        res_attrs = dict(span.resource.attributes) if getattr(span, "resource", None) and span.resource.attributes else {}
        resolved_service = attrs.get("service.name") or res_attrs.get("service.name") or self.service_name
        record = {
            "trace_id": format(ctx.trace_id, "032x"),
            "span_id": format(ctx.span_id, "016x"),
            "parent_span_id": format(parent.span_id, "016x") if parent else None,
            "name": span.name,
            "service_name": resolved_service,
            "start_time_ms": round(start_ns / 1_000_000.0, 2),
            "duration_ms": duration_ms,
            "status": span.status.status_code.name,
            "attributes": attrs,
        }
        with self._lock:
            self._spans.append(record)

    def get_spans(self, run_id: str | None = None, trace_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._spans)
        if run_id:
            by_run = [s for s in items if s["attributes"].get("trip.run_id") == run_id]
            if by_run:
                trace_ids = {s["trace_id"] for s in by_run}
                return [s for s in items if s["trace_id"] in trace_ids]
            return []
        if trace_id:
            return [s for s in items if s["trace_id"] == trace_id]
        return items

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


_LOCK = threading.Lock()
_PROVIDERS: dict[str, TracerProvider] = {}
_SHARED_RECORDER = InMemorySpanRecorder(service_name="travel-system")


def get_otlp_endpoints() -> list[str]:
    """Return unique OTLP HTTP endpoints configured via OTEL_EXPORTER_OTLP_ENDPOINT and PHOENIX_COLLECTOR_ENDPOINT."""
    raw: list[str] = []
    otel_ep = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if otel_ep:
        raw.extend(part.strip() for part in otel_ep.split(",") if part.strip())
    phoenix_ep = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip()
    if phoenix_ep:
        raw.append(phoenix_ep)

    seen: set[str] = set()
    unique: list[str] = []
    for url in raw:
        if url not in seen:
            seen.add(url)
            unique.append(url)
    return unique


def _is_probe_path(attributes: Any) -> bool:
    attrs = attributes or {}
    path = attrs.get("url.path") or attrs.get("http.route")
    return path in _IGNORED_TRACE_PATHS


class _IgnoreProbesSampler(Sampler):
    """Drop noisy probe/UI root traces (and their child spans via ParentBased)."""

    def should_sample(
        self,
        parent_context: Any,
        trace_id: int,
        name: str,
        kind: Any = None,
        attributes: Any = None,
        links: Any = None,
        trace_state: Any = None,
    ) -> SamplingResult:
        if _is_probe_path(attributes):
            return SamplingResult(Decision.DROP)
        return SamplingResult(Decision.RECORD_AND_SAMPLE)

    def get_description(self) -> str:
        return "IgnoreProbesSampler"


class _OpenInferenceEnricherProcessor(SpanProcessor):
    """Ensure every sampled span carries a valid OpenInference kind so Phoenix never logs 'unknown'."""

    def on_start(self, span: Span, parent_context: Any = None) -> None:
        attrs = getattr(span, "attributes", None) or {}
        if "openinference.span.kind" not in attrs:
            span.set_attribute("openinference.span.kind", "CHAIN")
        if "session.id" not in attrs and "trip.run_id" in attrs:
            span.set_attribute("session.id", attrs["trip.run_id"])

    def on_end(self, span: ReadableSpan) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def _serialize_io(value: Any) -> tuple[str, str]:
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str), "application/json"
    return str(value), "text/plain"


def tag_span(
    span: Any,
    *,
    kind: str,
    tags: Sequence[str] | None = None,
    session_id: str | None = None,
    input_value: Any = None,
    output_value: Any = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Attach OpenInference kind, searchable tag.tags, session.id, I/O, and metadata to an OTel span."""
    if span is None:
        return
    span.set_attribute("openinference.span.kind", kind)
    if tags:
        deduped = list(dict.fromkeys(str(t) for t in tags if t))
        if deduped:
            span.set_attribute("tag.tags", deduped)
    if session_id:
        span.set_attribute("session.id", session_id)
        span.set_attribute("trip.run_id", session_id)
    if input_value is not None:
        text, mime = _serialize_io(input_value)
        span.set_attribute("input.value", text)
        span.set_attribute("input.mime_type", mime)
    if output_value is not None:
        text, mime = _serialize_io(output_value)
        span.set_attribute("output.value", text)
        span.set_attribute("output.mime_type", mime)
    if metadata is not None:
        span.set_attribute("metadata", json.dumps(metadata, default=str))


def setup_telemetry(service_name: str) -> TracerProvider:
    """Configure OpenTelemetry TracerProvider with OTLP HTTP exporters (Jaeger + Phoenix) + in-memory recorder."""
    with _LOCK:
        if service_name in _PROVIDERS:
            return _PROVIDERS[service_name]

        project_name = os.getenv("PHOENIX_PROJECT_NAME", "travel-case-study").strip() or "travel-case-study"
        resource = Resource.create(
            {
                "service.name": service_name,
                "openinference.project.name": project_name,
            }
        )
        sampler = ParentBased(root=_IgnoreProbesSampler())
        provider = TracerProvider(resource=resource, sampler=sampler)
        provider.add_span_processor(_OpenInferenceEnricherProcessor())
        provider.add_span_processor(_SHARED_RECORDER)

        for otlp_endpoint in get_otlp_endpoints():
            exporter = OTLPSpanExporter(endpoint=otlp_endpoint, timeout=3)
            provider.add_span_processor(BatchSpanProcessor(exporter))

        # Only set the global TracerProvider once; in single-process local mode,
        # microservices share the same process and still emit spans via _SHARED_RECORDER.
        if isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider):
            trace.set_tracer_provider(provider)

        _PROVIDERS[service_name] = provider
        return provider


def get_tracer(name: str, service_name: str | None = None) -> trace.Tracer:
    if service_name:
        provider = _PROVIDERS.get(service_name) or setup_telemetry(service_name)
        return provider.get_tracer(name)
    return trace.get_tracer(name)


def inject_trace_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
    """Inject W3C traceparent / baggage headers into outbound HTTP requests."""
    carrier = dict(headers or {})
    inject(carrier)
    return carrier


def get_spans_for_run(run_id: str) -> list[dict[str, Any]]:
    """Return all recorded OpenTelemetry spans associated with a given run_id."""
    return _SHARED_RECORDER.get_spans(run_id=run_id)


_IGNORED_TRACE_PATHS = frozenset({"/health", "/api/health", "/inspector", "/favicon.ico", "/"})
_QUIET_ACCESS_SUBSTRINGS = ("GET /health ", "GET /api/health ", "GET /inspector ", "GET /favicon.ico ")


class _QuietProbeAccessFilter(logging.Filter):
    """Suppress noisy container healthcheck and 2s inspector polling lines from uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(sub in msg for sub in _QUIET_ACCESS_SUBSTRINGS)


def _install_quiet_access_log_filter() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _QuietProbeAccessFilter) for f in logger.filters):
        logger.addFilter(_QuietProbeAccessFilter())


def create_fastapi_app(service_name: str, **fastapi_kwargs: Any) -> FastAPI:
    """Create a FastAPI app with native ASGI OTel duplication disabled and W3C tracing middleware installed."""
    setup_telemetry(service_name)
    if "telemetry" in inspect.signature(FastAPI.__init__).parameters:
        fastapi_kwargs.setdefault(
            "telemetry",
            {"tracing": False, "operation_spans": False, "metrics": False, "logs": False},
        )
    app = FastAPI(**fastapi_kwargs)
    install_fastapi_tracing_middleware(app, service_name)
    return app


def install_fastapi_tracing_middleware(app: FastAPI, service_name: str) -> None:
    """Extract incoming W3C traceparent headers and create a SERVER span per HTTP request."""
    _install_quiet_access_log_filter()

    @app.middleware("http")
    async def _otel_http_middleware(request: Request, call_next: Any) -> Any:
        if request.url.path in _IGNORED_TRACE_PATHS:
            return await call_next(request)
        ctx = extract(dict(request.headers))
        tracer = get_tracer(f"{service_name}.http", service_name=service_name)
        span_name = f"{request.method} {request.url.path}"
        with tracer.start_as_current_span(span_name, context=ctx, kind=SpanKind.SERVER) as span:
            span.set_attribute("service.name", service_name)
            span.set_attribute("http.method", request.method)
            span.set_attribute("http.route", request.url.path)
            run_id = request.headers.get("x-trip-run-id")
            tag_span(
                span,
                kind="CHAIN",
                tags=["http-boundary", service_name],
                session_id=run_id,
            )
            try:
                response = await call_next(request)
                span.set_attribute("http.status_code", response.status_code)
                if response.status_code >= 500:
                    span.set_status(StatusCode.ERROR, f"HTTP {response.status_code}")
                return response
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(StatusCode.ERROR, str(exc))
                raise
