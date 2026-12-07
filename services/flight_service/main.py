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
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException
from fastapi.responses import RedirectResponse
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
from shared.telemetry import create_fastapi_app, get_tracer, tag_span

SERVICE_NAME = "flight-service"
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(SERVICE_NAME)

app = create_fastapi_app(SERVICE_NAME, title="Istanbul Flight & A2A Service", version="1.0.0")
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
    log_fn = logger.warning if status == "err" else logger.info
    log_fn("[flight-service] %s: %s", kind, detail)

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
        tag_span(
            span,
            kind="TOOL",
            tags=[
                "microservice:flight-service",
                "flights",
                duffel_provider_mode(),
                f"fault:{req.fault_mode}",
            ],
            input_value=f"dest={req.destination}, date={req.departure_date}, fault={req.fault_mode}, attempt={req.attempt}",
        )
        span.set_attribute("tool.name", "flight_service.search")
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
        tag_span(
            span,
            kind="TOOL",
            tags=["microservice:flight-service", "flights", "hold"],
            session_id=req.run_id,
            input_value=f"run_id={req.run_id}, flight={req.flight_id}, v={req.quote_version}",
        )
        span.set_attribute("tool.name", "flight_service.hold")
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
        tag_span(
            span,
            kind="TOOL",
            tags=["microservice:flight-service", "flights", "confirm"],
            session_id=req.run_id,
            input_value=f"run_id={req.run_id}, hold_id={req.hold_id}",
        )
        span.set_attribute("tool.name", "flight_service.confirm")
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
        tag_span(
            span,
            kind="TOOL",
            tags=["microservice:flight-service", "flights", "release"],
            session_id=req.run_id,
            input_value=f"run_id={req.run_id}, hold_id={req.hold_id}",
        )
        span.set_attribute("tool.name", "flight_service.release")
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
        tag_span(
            span,
            kind="TOOL",
            tags=["microservice:flight-service", "a2a-protocol", "disruption", req.scenario],
            input_value=f"task_id={req.task_id}, scenario={req.scenario}, affected={req.affected_flight_id}",
        )
        span.set_attribute("tool.name", "flight_service.a2a_task")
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


@app.get("/", include_in_schema=False)
async def root_to_swagger() -> RedirectResponse:
    """Redirect service root to FastAPI interactive Swagger UI (`/docs`)."""
    return RedirectResponse(url="/docs")
