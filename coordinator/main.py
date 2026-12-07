"""FastAPI Coordinator Server with SSE Streaming, LangGraph SQLite Checkpointing & Jaeger Tracing.

Endpoints:
  GET  /                         -> Interactive Case Study & 5-Pillar Web Dashboard
  GET  /api/health               -> Health of Coordinator, Redis, LLM tier, and Jaeger link
  POST /api/runs                 -> Start a new Istanbul Trip & Disruption Recovery run
  GET  /api/runs/{run_id}        -> Inspect checkpointed state, ReAct trace, RAG citations & eval
  POST /api/runs/{run_id}/resume -> Resume a paused HITL checkpoint (with stale-version & idempotency checks)
  GET  /api/runs/{run_id}/stream -> Live Server-Sent Events (SSE) stream of nodes, ReAct & OTel spans
  GET  /api/runs/{run_id}/trace  -> OpenTelemetry span waterfall + Jaeger deep-link URL

Learn more in the educational guides:
  docs/01-observability.md
  docs/06-langgraph-walkthrough.md
"""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from coordinator.cache_store import cache_store
from coordinator.config import settings
from coordinator.graph import build_travel_graph
from shared.schemas import ResumeTripRequest, RunTripRequest
from shared.telemetry import (
    get_spans_for_run,
    get_tracer,
    install_fastapi_tracing_middleware,
    setup_telemetry,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
SERVICE_NAME = "coordinator"
tracer = get_tracer(__name__, service_name=SERVICE_NAME)

# Per-run SSE subscriber queues for live streaming
_SUBSCRIBERS: dict[str, list[asyncio.Queue[dict[str, Any]]]] = {}


async def _publish_sse(run_id: str, event_type: str, data: dict[str, Any]) -> None:
    for queue in list(_SUBSCRIBERS.get(run_id, [])):
        await queue.put({"event": event_type, "data": data})


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings.ensure_dirs()
    setup_telemetry(SERVICE_NAME)
    await cache_store.connect()

    conn = await aiosqlite.connect(settings.checkpoint_db_path)
    checkpointer = AsyncSqliteSaver(conn)
    await checkpointer.setup()

    app.state.db_conn = conn
    app.state.checkpointer = checkpointer
    app.state.graph = build_travel_graph(checkpointer)
    try:
        yield
    finally:
        await cache_store.close()
        await conn.close()


app = FastAPI(
    title="Istanbul Trip & Disruption Recovery — Chapter 3 Case Study",
    version="1.0.0",
    lifespan=lifespan,
)
install_fastapi_tracing_middleware(app, SERVICE_NAME)


def _extract_pending_action(snapshot: Any) -> dict[str, Any] | None:
    """Read LangGraph interrupt payload if the run is currently paused for HITL."""
    if not snapshot or not getattr(snapshot, "tasks", None):
        return None
    for task in snapshot.tasks:
        interrupts = getattr(task, "interrupts", None) or []
        if interrupts:
            return interrupts[0].value
    return None


def _build_run_response(run_id: str, snapshot: Any, *, idempotent_replay: bool = False) -> dict[str, Any]:
    values: dict[str, Any] = dict(snapshot.values) if snapshot and snapshot.values else {}
    pending_action = _extract_pending_action(snapshot)
    spans = get_spans_for_run(run_id)
    trace_id = spans[0]["trace_id"] if spans else None

    status = values.get("status", "running")
    if pending_action:
        ptype = pending_action.get("type")
        if ptype == "missing_destination":
            status = "waiting_input"
        elif ptype == "budget_shortfall":
            status = "waiting_budget_decision"
        elif ptype == "approval":
            status = "waiting_approval"
        elif ptype == "post_booking":
            status = "post_booking"

    return {
        "run_id": run_id,
        "status": status,
        "pending_action": pending_action,
        "idempotent_replay": idempotent_replay,
        "request_text": values.get("request_text"),
        "budget_cap_usd": values.get("budget_cap_usd"),
        "brief": values.get("brief"),
        "selected_flight": values.get("selected_flight"),
        "selected_hotel": values.get("selected_hotel"),
        "weather": values.get("weather"),
        "weather_degraded": values.get("weather_degraded", False),
        "quote": values.get("quote"),
        "ledger": values.get("ledger"),
        "receipt": values.get("receipt"),
        "disruption_event": values.get("disruption_event"),
        "a2a_delegation": values.get("a2a_delegation"),
        "mcp_sync": values.get("mcp_sync"),
        "priority_queue": values.get("priority_queue"),
        "output_guardrail": values.get("output_guardrail"),
        "final_dossier": values.get("final_dossier"),
        "evaluation": values.get("evaluation"),
        "react_trace": values.get("react_trace", []),
        "rag_citations": values.get("rag_citations", []),
        "events": values.get("events", []),
        "audit_log": values.get("audit_log", []),
        "llm_usage": values.get("llm_usage", []),
        "spans": spans,
        "trace_id": trace_id,
        "jaeger_trace_url": f"{settings.jaeger_ui_url}/trace/{trace_id}" if trace_id else settings.jaeger_ui_url,
        "phoenix_ui_url": settings.phoenix_ui_url,
    }


async def _emit_delta_sse(run_id: str, prev_event_count: int, payload: dict[str, Any]) -> None:
    events = payload.get("events", [])
    for evt in events[prev_event_count:]:
        await _publish_sse(run_id, "node_active", {"node_id": evt["node_id"], "outcome": evt["outcome"]})
        await _publish_sse(run_id, "step_logged", evt)
    if payload.get("pending_action"):
        await _publish_sse(run_id, "run_paused", {"status": payload["status"], "pending_action": payload["pending_action"]})
    else:
        await _publish_sse(run_id, "run_completed", {"status": payload["status"]})


@app.get("/", include_in_schema=False)
async def serve_dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "service_mode": settings.service_mode,
        "llm_provider": settings.llm_provider,
        "fast_model": settings.fast_model if settings.llm_provider != "mock" else "mock-fast-v1",
        "reasoning_model": settings.reasoning_model if settings.llm_provider != "mock" else "mock-reasoning-v1",
        "cache": cache_store.health_info(),
        "jaeger_ui_url": settings.jaeger_ui_url,
        "phoenix_ui_url": settings.phoenix_ui_url,
        "ui_links": {
            "jaeger": settings.jaeger_ui_url,
            "phoenix": settings.phoenix_ui_url,
            "redis": settings.redis_ui_url,
            "dozzle": settings.dozzle_ui_url,
            "flight": settings.flight_ui_url,
            "hotel": settings.hotel_ui_url,
            "guide": settings.guide_ui_url,
            "langgraph_studio": settings.langgraph_studio_url,
            "duffel": "https://app.duffel.com",
        },
    }


@app.get("/api/graph/mermaid")
async def get_graph_mermaid() -> dict[str, Any]:
    """Return the compiled LangGraph StateGraph topology as Mermaid syntax."""
    try:
        drawable = app.state.graph.get_graph(xray=True)
    except Exception:
        drawable = app.state.graph.get_graph()
    return {
        "mermaid": drawable.draw_mermaid(),
        "nodes": list(drawable.nodes.keys()),
        "edge_count": len(drawable.edges),
    }


@app.post("/api/runs")
async def start_run(req: RunTripRequest) -> dict[str, Any]:
    run_id = f"run-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": run_id}, "recursion_limit": settings.graph_recursion_limit}
    initial_state: dict[str, Any] = {
        "run_id": run_id,
        "request_text": req.request_text,
        "budget_cap_usd": req.budget_cap_usd,
        "config": req.model_dump(),
        "replan_count": 0,
        "activity_tier": "standard",
        "react_trace": [],
        "rag_citations": [],
        "events": [],
        "audit_log": [],
        "llm_usage": [],
    }

    with tracer.start_as_current_span("workflow.start_run") as span:
        span.set_attribute("openinference.span.kind", "AGENT")
        span.set_attribute("session.id", run_id)
        span.set_attribute("trip.run_id", run_id)
        span.set_attribute("input.value", req.request_text[:500])
        await app.state.graph.ainvoke(initial_state, config=config)
        snapshot = await app.state.graph.aget_state(config)
        response = _build_run_response(run_id, snapshot)
        span.set_attribute(
            "output.value",
            json.dumps(
                {
                    "status": response["status"],
                    "quote_total": (response.get("quote") or {}).get("total_usd"),
                    "receipt": (response.get("receipt") or {}).get("receipt_code"),
                }
            ),
        )

    await _emit_delta_sse(run_id, 0, response)
    return response


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, Any]:
    config = {"configurable": {"thread_id": run_id}}
    snapshot = await app.state.graph.aget_state(config)
    if not snapshot or not snapshot.values:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return _build_run_response(run_id, snapshot)


@app.post("/api/runs/{run_id}/resume")
async def resume_run(run_id: str, req: ResumeTripRequest) -> dict[str, Any]:
    config = {"configurable": {"thread_id": run_id}, "recursion_limit": settings.graph_recursion_limit}
    snapshot = await app.state.graph.aget_state(config)
    if not snapshot or not snapshot.values:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

    values = dict(snapshot.values)
    current_quote = values.get("quote") or {}
    prev_event_count = len(values.get("events", []))

    # Stale Quote Version Guard + Idempotent Approve Guard (Pillar 5)
    if req.action == "approve_quote":
        req_version = req.payload.get("quote_version")
        cur_version = current_quote.get("version")
        if req_version is not None and cur_version is not None and int(req_version) != int(cur_version):
            raise HTTPException(
                status_code=409,
                detail=f"Stale quote version blocked: requested v{req_version}, current active quote is v{cur_version}",
            )
        if current_quote.get("status") == "confirmed":
            return _build_run_response(run_id, snapshot, idempotent_replay=True)

    resume_payload: dict[str, Any] = {"action": req.action, **req.payload}
    with tracer.start_as_current_span("workflow.resume_run") as span:
        span.set_attribute("openinference.span.kind", "AGENT")
        span.set_attribute("session.id", run_id)
        span.set_attribute("trip.run_id", run_id)
        span.set_attribute("hitl.action", req.action)
        span.set_attribute("input.value", json.dumps(resume_payload)[:500])
        await app.state.graph.ainvoke(Command(resume=resume_payload), config=config)
        updated_snapshot = await app.state.graph.aget_state(config)
        response = _build_run_response(run_id, updated_snapshot)
        span.set_attribute(
            "output.value",
            json.dumps(
                {
                    "status": response["status"],
                    "quote_total": (response.get("quote") or {}).get("total_usd"),
                    "receipt": (response.get("receipt") or {}).get("receipt_code"),
                }
            ),
        )

    await _emit_delta_sse(run_id, prev_event_count, response)
    return response


@app.get("/api/runs/{run_id}/trace")
async def get_run_trace(run_id: str) -> dict[str, Any]:
    spans = get_spans_for_run(run_id)
    trace_id = spans[0]["trace_id"] if spans else None
    return {
        "run_id": run_id,
        "trace_id": trace_id,
        "jaeger_trace_url": f"{settings.jaeger_ui_url}/trace/{trace_id}" if trace_id else settings.jaeger_ui_url,
        "phoenix_ui_url": settings.phoenix_ui_url,
        "span_count": len(spans),
        "spans": spans,
    }


@app.get("/api/runs/{run_id}/stream")
async def stream_run(run_id: str, once: bool = False) -> StreamingResponse:
    """Server-Sent Events (SSE) endpoint streaming live node, ReAct & OTel events."""
    config = {"configurable": {"thread_id": run_id}}
    snapshot = await app.state.graph.aget_state(config)
    if not snapshot or not snapshot.values:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    _SUBSCRIBERS.setdefault(run_id, []).append(queue)

    async def event_generator() -> AsyncIterator[str]:
        try:
            initial = _build_run_response(run_id, snapshot)
            for evt in initial["events"]:
                yield f"event: step_logged\ndata: {json.dumps(evt)}\n\n"
            for span in initial["spans"]:
                yield f"event: otel_span\ndata: {json.dumps(span)}\n\n"
            yield f"event: snapshot\ndata: {json.dumps({'status': initial['status'], 'pending_action': initial['pending_action']})}\n\n"

            if once or initial["status"] in ("completed", "blocked", "failed_rolled_back"):
                yield f"event: run_completed\ndata: {json.dumps({'status': initial['status']})}\n\n"
                return

            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: {msg['event']}\ndata: {json.dumps(msg['data'])}\n\n"
                    if msg["event"] == "run_completed":
                        break
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            subs = _SUBSCRIBERS.get(run_id, [])
            if queue in subs:
                subs.remove(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
