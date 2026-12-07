"""Isolated Flight Microservice & A2A Airline Rebooking Peer Agent (port 8001).

Demonstrates:
- Pillar 3 (Isolation): Separate FastAPI process/container owning flight inventory & holds.
- Pillar 5 (Fault Tolerance): Controllable 503 fault injection (`transient_503`, `persistent_503`)
  plus idempotent `operation_id` hold/confirm/release endpoints.
- A2A Protocol: Exposes `/.well-known/agent.json` Agent Card and `/a2a/tasks` for post-booking
  disruption replacement quotes.

Learn more in the educational guide:
  docs/03-isolation-docker.md
"""

from __future__ import annotations

import json
from collections import deque
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from services.flight_service.providers import (
    cancel_duffel_order,
    confirm_duffel_order,
    create_duffel_hold,
    duffel_provider_mode,
    is_duffel_offer,
    search_duffel_flights,
)
from shared.schemas import FlightOption
from shared.service_ui import render_service_console
from shared.telemetry import get_tracer, install_fastapi_tracing_middleware, setup_telemetry

SERVICE_NAME = "flight-service"
setup_telemetry(SERVICE_NAME)

app = FastAPI(title="Istanbul Flight & A2A Service", version="1.0.0")
install_fastapi_tracing_middleware(app, SERVICE_NAME)
tracer = get_tracer(__name__, service_name=SERVICE_NAME)

# In-memory container-local state (never shared with coordinator RAM)
_HOLDS: dict[str, dict[str, Any]] = {}
_OPERATIONS: dict[str, dict[str, Any]] = {}
_RECENT_EVENTS: deque[dict[str, Any]] = deque(maxlen=40)
_A2A_TASKS: list[dict[str, Any]] = []
_FAULTS_INJECTED = 0


def _record_event(kind: str, detail: str, status: str = "ok") -> None:
    _RECENT_EVENTS.appendleft(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "detail": detail,
            "status": status,
        }
    )

FLIGHT_CATALOG: dict[str, list[FlightOption]] = {
    "2026-05-10": [
        FlightOption(
            flight_id="IST-TK204",
            airline="Anatolia Sky (Simulated)",
            route="AMS -> IST -> AMS",
            departure_date="2026-05-10",
            return_date="2026-05-13",
            arrival_date="2026-05-10",
            price_usd=260.0,
            refundable=True,
            fare_terms="Economy Flex, 1 carry-on + 20kg bag",
            provider="primary-gds-v1",
        ),
        FlightOption(
            flight_id="IST-PC412",
            airline="Bosphorus Air (Simulated)",
            route="AMS -> SAW -> AMS",
            departure_date="2026-05-10",
            return_date="2026-05-13",
            arrival_date="2026-05-10",
            price_usd=275.0,
            refundable=False,
            fare_terms="Basic Economy, 1 carry-on only",
            provider="primary-gds-v1",
        ),
    ],
    "2026-06-14": [
        FlightOption(
            flight_id="IST-TK518",
            airline="Anatolia Sky (Simulated)",
            route="AMS -> IST -> AMS",
            departure_date="2026-06-14",
            return_date="2026-06-17",
            arrival_date="2026-06-14",
            price_usd=310.0,
            refundable=True,
            fare_terms="Summer Peak Flex, 1 carry-on + 20kg bag",
            provider="primary-gds-v1",
        ),
    ],
}

REPLACEMENT_FLIGHTS: dict[str, dict[str, Any]] = {
    "affordable_15": {
        "flight": FlightOption(
            flight_id="IST-TK208-R",
            airline="Anatolia Sky (A2A Protected)",
            route="AMS -> IST -> AMS (Evening Return)",
            departure_date="2026-05-10",
            return_date="2026-05-13",
            arrival_date="2026-05-10",
            price_usd=275.0,
            refundable=True,
            fare_terms="Protected rebooking fare, +$15 net fare difference",
            provider="a2a://anatolia-sky-rebooker",
            is_replacement=True,
        ),
        "airline_credit_usd": 260.0,
    },
    "over_budget_25": {
        "flight": FlightOption(
            flight_id="IST-TK212-R",
            airline="Bosphorus Air (A2A Rebooker)",
            route="AMS -> IST -> AMS (Late Return)",
            departure_date="2026-05-10",
            return_date="2026-05-13",
            arrival_date="2026-05-10",
            price_usd=285.0,
            refundable=True,
            fare_terms="Last-seat rebooking fare, +$25 net fare difference",
            provider="a2a://anatolia-sky-rebooker",
            is_replacement=True,
        ),
        "airline_credit_usd": 260.0,
    },
}


class FlightSearchRequest(BaseModel):
    destination: str = Field(..., min_length=2)
    departure_date: str = Field(default="2026-05-10", pattern=r"^\d{4}-\d{2}-\d{2}$")
    fault_mode: Literal["none", "transient_503", "persistent_503"] = "none"
    attempt: int = Field(default=1, ge=1)


class FlightHoldRequest(BaseModel):
    run_id: str
    flight_id: str
    quote_version: int
    operation_id: str


class FlightConfirmOrReleaseRequest(BaseModel):
    run_id: str
    hold_id: str
    operation_id: str


class A2ATaskRequest(BaseModel):
    task_id: str
    skill: str = "quote_replacement"
    affected_flight_id: str = "IST-TK204"
    scenario: Literal["affordable_15", "over_budget_25"] = "affordable_15"


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME, "provider_mode": duffel_provider_mode()}


@app.post("/search")
async def search_flights(req: FlightSearchRequest) -> dict[str, Any]:
    global _FAULTS_INJECTED
    with tracer.start_as_current_span("flight_service.search") as span:
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "flight_service.search")
        span.set_attribute("input.value", f"dest={req.destination}, date={req.departure_date}, fault={req.fault_mode}, attempt={req.attempt}")
        span.set_attribute("flight.destination", req.destination)
        span.set_attribute("flight.fault_mode", req.fault_mode)
        span.set_attribute("flight.attempt", req.attempt)

        if req.fault_mode == "transient_503" and req.attempt == 1:
            _FAULTS_INJECTED += 1
            _record_event("search", f"503 transient outage injected for {req.destination} (attempt 1)", status="err")
            raise HTTPException(
                status_code=503,
                detail="Primary GDS temporary 503 timeout on attempt 1 (retryable)",
            )
        if req.fault_mode == "persistent_503":
            _FAULTS_INJECTED += 1
            _record_event("search", f"503 persistent outage injected for {req.destination}", status="err")
            raise HTTPException(
                status_code=503,
                detail="Primary GDS persistent 503 outage (fallback required)",
            )

        live, fallback_reason = await search_duffel_flights(req.destination, req.departure_date)
        if fallback_reason:
            span.set_attribute("provider.fallback_reason", fallback_reason)
            _record_event("search", f"Duffel fallback -> fixtures ({fallback_reason})", status="wait")
        options = live or FLIGHT_CATALOG.get(req.departure_date, FLIGHT_CATALOG["2026-05-10"])
        span.set_attribute("output.value", f"{len(options)} options from {options[0].provider}")
        _record_event("search", f"Returned {len(options)} options ({options[0].provider}) for {req.destination}")
        return {
            "provider": options[0].provider,
            "options": [o.model_dump() for o in options],
        }


@app.post("/hold")
async def hold_flight(req: FlightHoldRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("flight_service.hold") as span:
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "flight_service.hold")
        span.set_attribute("input.value", f"run_id={req.run_id}, flight={req.flight_id}, v={req.quote_version}")
        span.set_attribute("trip.run_id", req.run_id)
        span.set_attribute("flight.operation_id", req.operation_id)
        if req.operation_id in _OPERATIONS:
            _record_event("hold", f"Idempotent replay for op {req.operation_id}", status="edit")
            return _OPERATIONS[req.operation_id]

        hold_id = f"FLT-HOLD-{req.run_id[-4:].upper()}-V{req.quote_version}"
        record: dict[str, Any] = {
            "hold_id": hold_id,
            "run_id": req.run_id,
            "flight_id": req.flight_id,
            "status": "held",
            "quote_version": req.quote_version,
            "provider_mode": duffel_provider_mode(),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        if is_duffel_offer(req.flight_id):
            duffel_hold = await create_duffel_hold(req.flight_id, req.run_id)
            if duffel_hold:
                record["duffel_order_id"] = duffel_hold["order_id"]
                record["booking_reference"] = duffel_hold["booking_reference"]
                record["total_amount"] = duffel_hold["total_amount"]
                record["total_currency"] = duffel_hold["total_currency"]
                record["payment_required_by"] = duffel_hold.get("payment_required_by")

        _HOLDS[hold_id] = record
        _OPERATIONS[req.operation_id] = record
        span.set_attribute("output.value", json.dumps(record))
        _record_event("hold", f"Created {hold_id} for {req.flight_id} (v{req.quote_version})", status="wait")
        return record


@app.post("/confirm")
async def confirm_flight(req: FlightConfirmOrReleaseRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("flight_service.confirm") as span:
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "flight_service.confirm")
        span.set_attribute("input.value", f"run_id={req.run_id}, hold_id={req.hold_id}")
        span.set_attribute("trip.run_id", req.run_id)
        span.set_attribute("flight.operation_id", req.operation_id)
        if req.operation_id in _OPERATIONS:
            _record_event("confirm", f"Idempotent replay for op {req.operation_id}", status="edit")
            return _OPERATIONS[req.operation_id]

        rec = _HOLDS.get(req.hold_id)
        if not rec:
            raise HTTPException(status_code=404, detail=f"Unknown hold_id {req.hold_id}")
        if rec.get("duffel_order_id"):
            paid = await confirm_duffel_order(
                rec["duffel_order_id"],
                rec.get("total_amount", "0"),
                rec.get("total_currency", "USD"),
            )
            if paid:
                rec["duffel_payment_id"] = paid.get("id")
        rec["status"] = "confirmed"
        rec["pnr"] = rec.get("booking_reference") or f"TK{req.run_id[-4:].upper()}"
        _OPERATIONS[req.operation_id] = dict(rec)
        span.set_attribute("output.value", json.dumps(_OPERATIONS[req.operation_id]))
        _record_event("confirm", f"Confirmed {req.hold_id} -> PNR {rec['pnr']}", status="ok")
        return _OPERATIONS[req.operation_id]


@app.post("/release")
async def release_flight(req: FlightConfirmOrReleaseRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("flight_service.release") as span:
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "flight_service.release")
        span.set_attribute("input.value", f"run_id={req.run_id}, hold_id={req.hold_id}")
        span.set_attribute("trip.run_id", req.run_id)
        span.set_attribute("flight.operation_id", req.operation_id)
        if req.operation_id in _OPERATIONS:
            _record_event("release", f"Idempotent replay for op {req.operation_id}", status="edit")
            return _OPERATIONS[req.operation_id]

        rec = _HOLDS.get(req.hold_id, {"hold_id": req.hold_id, "run_id": req.run_id, "flight_id": "unknown"})
        if rec.get("duffel_order_id"):
            cancelled = await cancel_duffel_order(rec["duffel_order_id"])
            if cancelled:
                rec["duffel_cancellation_id"] = cancelled.get("id")
        rec["status"] = "released"
        _HOLDS[req.hold_id] = rec
        _OPERATIONS[req.operation_id] = dict(rec)
        span.set_attribute("output.value", json.dumps(_OPERATIONS[req.operation_id]))
        _record_event("release", f"Released/rolled back {req.hold_id}", status="err")
        return _OPERATIONS[req.operation_id]


# ---------------------------------------------------------------------------
# A2A (Agent-to-Agent) Protocol Endpoints (Slide 12 & Slide 14)
# ---------------------------------------------------------------------------
@app.get("/.well-known/agent.json")
async def get_agent_card() -> dict[str, Any]:
    """Opaque A2A Agent Card advertising external airline rebooking skills."""
    return {
        "agent_id": "a2a://anatolia-sky-rebooker",
        "name": "Anatolia Sky Disruption Rebooking Agent",
        "protocol": "A2A/1.0",
        "skills": ["quote_replacement", "verify_fare_credit"],
        "endpoints": {"tasks": "/a2a/tasks"},
    }


@app.post("/a2a/tasks")
async def submit_a2a_task(req: A2ATaskRequest) -> dict[str, Any]:
    """Handle an A2A replacement-flight delegation task."""
    with tracer.start_as_current_span("flight_service.a2a_task") as span:
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "flight_service.a2a_task")
        span.set_attribute("input.value", f"task_id={req.task_id}, scenario={req.scenario}, affected={req.affected_flight_id}")
        span.set_attribute("a2a.task_id", req.task_id)
        span.set_attribute("a2a.scenario", req.scenario)
        entry = REPLACEMENT_FLIGHTS[req.scenario]
        flight_dict = entry["flight"].model_dump()
        result = {
            "task_id": req.task_id,
            "state": "completed",
            "agent_id": "a2a://anatolia-sky-rebooker",
            "artifact": {
                "replacement_flight": flight_dict,
                "airline_credit_usd": entry["airline_credit_usd"],
                "affected_flight_id": req.affected_flight_id,
            },
        }
        _A2A_TASKS.insert(
            0,
            {
                "task_id": req.task_id,
                "scenario": req.scenario,
                "affected_flight_id": req.affected_flight_id,
                "replacement_flight_id": flight_dict["flight_id"],
                "price_usd": flight_dict["price_usd"],
                "airline_credit_usd": entry["airline_credit_usd"],
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        del _A2A_TASKS[25:]
        span.set_attribute("output.value", f"replacement={flight_dict['flight_id']} (${flight_dict['price_usd']})")
        _record_event("a2a", f"A2A {req.task_id} -> {flight_dict['flight_id']} (${flight_dict['price_usd']:.0f})", status="edit")
        return result


@app.get("/inspector")
async def inspector_state() -> dict[str, Any]:
    """Live container-local state for the Flight Service Inspector UI."""
    holds = list(_HOLDS.values())
    ops = [
        {"operation_id": op_id, **payload}
        for op_id, payload in list(_OPERATIONS.items())[-25:]
    ]
    catalog = [opt.model_dump() for opts in FLIGHT_CATALOG.values() for opt in opts]
    return {
        "service": SERVICE_NAME,
        "port": 8001,
        "provider_mode": duffel_provider_mode(),
        "counts": {
            "catalog_count": len(catalog),
            "active_holds": sum(1 for h in holds if h.get("status") == "held"),
            "confirmed_holds": sum(1 for h in holds if h.get("status") == "confirmed"),
            "released_holds": sum(1 for h in holds if h.get("status") == "released"),
            "operations_count": len(_OPERATIONS),
            "faults_injected": _FAULTS_INJECTED,
            "a2a_tasks_count": len(_A2A_TASKS),
        },
        "catalog": catalog,
        "holds": list(reversed(holds)),
        "operations": list(reversed(ops)),
        "agent_card": await get_agent_card(),
        "a2a_tasks": _A2A_TASKS,
        "recent_events": list(_RECENT_EVENTS),
    }


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def flight_inspector_ui() -> HTMLResponse:
    body = """
    <div class="kpi-grid" id="kpis"></div>

    <div class="grid-2">
      <div class="card">
        <h2>Container-Local Flight Holds &amp; Idempotency</h2>
        <p class="muted">Owned exclusively by <span class="mono">flight-service</span> RAM. Watch holds move <span class="pill wait">held</span> &rarr; <span class="pill ok">confirmed</span> or <span class="pill err">released</span> on atomic rollback.</p>
        <table>
          <thead><tr><th>Hold ID</th><th>Flight</th><th>Status</th><th>PNR</th><th>Ver</th></tr></thead>
          <tbody id="holds-body"><tr><td colspan="5" class="muted">No holds yet.</td></tr></tbody>
        </table>
      </div>

      <div class="card">
        <h2>A2A Airline Rebooking Agent (<span class="mono">/.well-known/agent.json</span>)</h2>
        <p class="muted">External peer agent delegating post-booking replacement quotes via <span class="mono">POST /a2a/tasks</span>.</p>
        <div class="btn-row">
          <button class="gold" onclick="testA2A('affordable_15')">Test A2A: +$15 Replacement</button>
          <button class="secondary" onclick="testA2A('over_budget_25')">Test A2A: +$25 Shortfall</button>
        </div>
        <pre id="agent-card-pre">Loading Agent Card...</pre>
        <table>
          <thead><tr><th>Task ID</th><th>Scenario</th><th>Replacement</th><th>Price / Credit</th></tr></thead>
          <tbody id="a2a-body"><tr><td colspan="4" class="muted">No A2A tasks yet.</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <h2>Flight Catalog Inventory</h2>
        <table>
          <thead><tr><th>Flight</th><th>Airline</th><th>Route</th><th>Date</th><th>Price</th><th>Provider</th></tr></thead>
          <tbody id="catalog-body"></tbody>
        </table>
      </div>

      <div class="card">
        <h2>Recent Service Activity</h2>
        <table>
          <thead><tr><th>Type</th><th>Detail</th><th>Time</th></tr></thead>
          <tbody id="events-body"><tr><td colspan="3" class="muted">Waiting for requests...</td></tr></tbody>
        </table>
      </div>
    </div>
    """
    script = """
    async function testA2A(scenario) {
      const taskId = 'UI-A2A-' + Math.random().toString(16).slice(2, 6).toUpperCase();
      await fetch('/a2a/tasks', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ task_id: taskId, affected_flight_id: 'IST-TK204', scenario })
      });
      await refreshInspector();
    }

    function statusPill(st) {
      const cls = st === 'confirmed' || st === 'ok' ? 'ok' : st === 'released' || st === 'err' ? 'err' : st === 'edit' ? 'edit' : 'wait';
      return `<span class="pill ${cls}">${escapeHtml(st)}</span>`;
    }

    async function refreshInspector() {
      try {
        const res = await fetch('/inspector');
        const data = await res.json();
        document.getElementById('status-pill').textContent = 'Healthy · ' + new Date().toLocaleTimeString();
        const c = data.counts;
        document.getElementById('kpis').innerHTML = [
          ['Provider Mode', data.provider_mode || 'fixture'],
          ['Active Holds', c.active_holds],
          ['Confirmed PNRs', c.confirmed_holds],
          ['Released / Rolled Back', c.released_holds],
          ['503 Faults Injected', c.faults_injected],
          ['A2A Tasks', c.a2a_tasks_count],
          ['Idempotent Ops', c.operations_count],
        ].map(([k, v]) => `<div class="kpi"><div class="kpi-label">${escapeHtml(k)}</div><div class="kpi-val" style="font-size:${typeof v === 'string' ? '16px' : '22px'};">${escapeHtml(v)}</div></div>`).join('');

        document.getElementById('holds-body').innerHTML = data.holds.length
          ? data.holds.map(h => `<tr>
              <td class="mono">${escapeHtml(h.hold_id)}</td>
              <td class="mono">${escapeHtml(h.flight_id)}</td>
              <td>${statusPill(h.status)}</td>
              <td class="mono">${escapeHtml(h.pnr || '-')}</td>
              <td>v${escapeHtml(h.quote_version || '-')}</td>
            </tr>`).join('')
          : '<tr><td colspan="5" class="muted">No holds yet. Run a trip from Coordinator (:8000).</td></tr>';

        document.getElementById('agent-card-pre').textContent = JSON.stringify(data.agent_card, null, 2);
        document.getElementById('a2a-body').innerHTML = data.a2a_tasks.length
          ? data.a2a_tasks.map(t => `<tr>
              <td class="mono">${escapeHtml(t.task_id)}</td>
              <td class="mono">${escapeHtml(t.scenario)}</td>
              <td class="mono">${escapeHtml(t.replacement_flight_id)}</td>
              <td class="mono">$${escapeHtml(t.price_usd)} / $${escapeHtml(t.airline_credit_usd)}</td>
            </tr>`).join('')
          : '<tr><td colspan="4" class="muted">No A2A disruption tasks yet.</td></tr>';

        document.getElementById('catalog-body').innerHTML = data.catalog.map(f => `<tr>
          <td class="mono">${escapeHtml(f.flight_id)}</td>
          <td>${escapeHtml(f.airline)}</td>
          <td class="mono">${escapeHtml(f.route)}</td>
          <td class="mono">${escapeHtml(f.departure_date)}</td>
          <td class="mono">$${escapeHtml(f.price_usd)}</td>
          <td class="mono">${escapeHtml(f.provider)}</td>
        </tr>`).join('');

        document.getElementById('events-body').innerHTML = data.recent_events.length
          ? data.recent_events.map(e => `<tr>
              <td>${statusPill(e.status)} <span class="mono">${escapeHtml(e.kind)}</span></td>
              <td>${escapeHtml(e.detail)}</td>
              <td class="mono muted">${escapeHtml(e.timestamp.slice(11, 19))}</td>
            </tr>`).join('')
          : '<tr><td colspan="3" class="muted">Waiting for requests...</td></tr>';
      } catch (err) {
        document.getElementById('status-pill').textContent = 'Inspector error';
      }
    }
    """
    return HTMLResponse(
        render_service_console(
            title="Flight & A2A Rebooking Microservice",
            subtitle="Isolated flight inventory, GDS 503 fault injection, idempotent holds, and A2A peer agent",
            service_name=SERVICE_NAME,
            port=8001,
            pillar_badge="Pillar 3 · Isolation & A2A",
            body_html=body,
            script_js=script,
        )
    )
