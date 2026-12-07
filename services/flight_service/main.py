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

import os
from datetime import datetime, timezone
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from shared.schemas import FlightOption
from shared.telemetry import get_tracer, install_fastapi_tracing_middleware, setup_telemetry

SERVICE_NAME = "flight-service"
setup_telemetry(SERVICE_NAME)

app = FastAPI(title="Istanbul Flight & A2A Service", version="1.0.0")
install_fastapi_tracing_middleware(app, SERVICE_NAME)
tracer = get_tracer(__name__, service_name=SERVICE_NAME)

# In-memory container-local state (never shared with coordinator RAM)
_HOLDS: dict[str, dict[str, Any]] = {}
_OPERATIONS: dict[str, dict[str, Any]] = {}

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


async def _try_amadeus_sandbox(departure_date: str) -> list[FlightOption] | None:
    """Optional real Amadeus Self-Service Sandbox lookup when credentials are supplied."""
    cid = os.getenv("AMADEUS_CLIENT_ID", "").strip()
    csec = os.getenv("AMADEUS_CLIENT_SECRET", "").strip()
    if not (cid and csec):
        return None
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            tok_resp = await client.post(
                "https://test.api.amadeus.com/v1/security/oauth2/token",
                data={"grant_type": "client_credentials", "client_id": cid, "client_secret": csec},
            )
            tok_resp.raise_for_status()
            token = tok_resp.json()["access_token"]
            offers = await client.get(
                "https://test.api.amadeus.com/v2/shopping/flight-offers",
                headers={"Authorization": f"Bearer {token}"},
                params={
                    "originLocationCode": "AMS",
                    "destinationLocationCode": "IST",
                    "departureDate": departure_date,
                    "adults": 1,
                    "currencyCode": "USD",
                    "max": 2,
                },
            )
            offers.raise_for_status()
            data = offers.json().get("data", [])
            if not data:
                return None
            return [
                FlightOption(
                    flight_id=f"AMADEUS-{item['id']}",
                    airline="Amadeus Sandbox Carrier",
                    route="AMS -> IST -> AMS",
                    departure_date=departure_date,
                    return_date="2026-05-13",
                    arrival_date=departure_date,
                    price_usd=float(item["price"]["total"]),
                    refundable=True,
                    fare_terms="Live Amadeus Test Sandbox offer",
                    provider="amadeus-sandbox",
                )
                for item in data
            ]
    except Exception:
        return None


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}


@app.post("/search")
async def search_flights(req: FlightSearchRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("flight_service.search") as span:
        span.set_attribute("flight.destination", req.destination)
        span.set_attribute("flight.fault_mode", req.fault_mode)
        span.set_attribute("flight.attempt", req.attempt)

        if req.fault_mode == "transient_503" and req.attempt == 1:
            raise HTTPException(
                status_code=503,
                detail="Primary GDS temporary 503 timeout on attempt 1 (retryable)",
            )
        if req.fault_mode == "persistent_503":
            raise HTTPException(
                status_code=503,
                detail="Primary GDS persistent 503 outage (fallback required)",
            )

        live = await _try_amadeus_sandbox(req.departure_date)
        options = live or FLIGHT_CATALOG.get(req.departure_date, FLIGHT_CATALOG["2026-05-10"])
        return {
            "provider": options[0].provider,
            "options": [o.model_dump() for o in options],
        }


@app.post("/hold")
async def hold_flight(req: FlightHoldRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("flight_service.hold") as span:
        span.set_attribute("trip.run_id", req.run_id)
        span.set_attribute("flight.operation_id", req.operation_id)
        if req.operation_id in _OPERATIONS:
            return _OPERATIONS[req.operation_id]

        hold_id = f"FLT-HOLD-{req.run_id[-4:].upper()}-V{req.quote_version}"
        record = {
            "hold_id": hold_id,
            "flight_id": req.flight_id,
            "status": "held",
            "quote_version": req.quote_version,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _HOLDS[hold_id] = record
        _OPERATIONS[req.operation_id] = record
        return record


@app.post("/confirm")
async def confirm_flight(req: FlightConfirmOrReleaseRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("flight_service.confirm") as span:
        span.set_attribute("trip.run_id", req.run_id)
        span.set_attribute("flight.operation_id", req.operation_id)
        if req.operation_id in _OPERATIONS:
            return _OPERATIONS[req.operation_id]

        rec = _HOLDS.get(req.hold_id)
        if not rec:
            raise HTTPException(status_code=404, detail=f"Unknown hold_id {req.hold_id}")
        rec["status"] = "confirmed"
        rec["pnr"] = f"TK{req.run_id[-4:].upper()}"
        _OPERATIONS[req.operation_id] = dict(rec)
        return _OPERATIONS[req.operation_id]


@app.post("/release")
async def release_flight(req: FlightConfirmOrReleaseRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("flight_service.release") as span:
        span.set_attribute("trip.run_id", req.run_id)
        span.set_attribute("flight.operation_id", req.operation_id)
        if req.operation_id in _OPERATIONS:
            return _OPERATIONS[req.operation_id]

        rec = _HOLDS.get(req.hold_id, {"hold_id": req.hold_id, "flight_id": "unknown"})
        rec["status"] = "released"
        _OPERATIONS[req.operation_id] = dict(rec)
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
        span.set_attribute("a2a.task_id", req.task_id)
        span.set_attribute("a2a.scenario", req.scenario)
        entry = REPLACEMENT_FLIGHTS[req.scenario]
        return {
            "task_id": req.task_id,
            "state": "completed",
            "agent_id": "a2a://anatolia-sky-rebooker",
            "artifact": {
                "replacement_flight": entry["flight"].model_dump(),
                "airline_credit_usd": entry["airline_credit_usd"],
                "affected_flight_id": req.affected_flight_id,
            },
        }
