"""Isolated Hotel Microservice (port 8002).

Demonstrates:
- Pillar 3 (Isolation): Independent container/process owning hotel inventory & holds.
- Pillar 5 (Fault Tolerance): Supports `sold_out_primary=True` fallback and
  `simulate_hold_failure=True` so students can observe atomic compensating rollback
  releasing the already-held flight when a hotel hold fails.

Learn more in the educational guide:
  docs/03-isolation-docker.md
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from shared.schemas import HotelOption
from shared.telemetry import get_tracer, install_fastapi_tracing_middleware, setup_telemetry

SERVICE_NAME = "hotel-service"
setup_telemetry(SERVICE_NAME)

app = FastAPI(title="Istanbul Hotel Service", version="1.0.0")
install_fastapi_tracing_middleware(app, SERVICE_NAME)
tracer = get_tracer(__name__, service_name=SERVICE_NAME)

_HOLDS: dict[str, dict[str, Any]] = {}
_OPERATIONS: dict[str, dict[str, Any]] = {}

HOTELS: list[HotelOption] = [
    HotelOption(
        hotel_id="HTL-SULTAN-01",
        name="Sultanahmet Courtyard Inn (Simulated)",
        neighborhood="Sultanahmet",
        check_in="2026-05-10",
        check_out="2026-05-13",
        nights=3,
        price_usd=240.0,
        available=True,
        cancellation_policy="Free cancellation until 48h prior",
    ),
    HotelOption(
        hotel_id="HTL-KARAKOY-02",
        name="Karakoy Harbor Loft (Simulated)",
        neighborhood="Karakoy",
        check_in="2026-05-10",
        check_out="2026-05-13",
        nights=3,
        price_usd=250.0,
        available=True,
        cancellation_policy="Free cancellation until 24h prior",
    ),
    HotelOption(
        hotel_id="HTL-GALATA-03",
        name="Galata Terrace Suites (Simulated)",
        neighborhood="Galata",
        check_in="2026-05-10",
        check_out="2026-05-13",
        nights=3,
        price_usd=270.0,
        available=True,
        cancellation_policy="Non-refundable promotional rate",
    ),
]


class HotelSearchRequest(BaseModel):
    destination: str = Field(..., min_length=2)
    check_in: str = Field(default="2026-05-10")
    check_out: str = Field(default="2026-05-13")
    sold_out_primary: bool = False


class HotelHoldRequest(BaseModel):
    run_id: str
    hotel_id: str
    quote_version: int
    operation_id: str
    simulate_hold_failure: bool = False


class HotelConfirmOrReleaseRequest(BaseModel):
    run_id: str
    hold_id: str
    operation_id: str


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}


@app.post("/search")
async def search_hotels(req: HotelSearchRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("hotel_service.search") as span:
        span.set_attribute("hotel.destination", req.destination)
        span.set_attribute("hotel.sold_out_primary", req.sold_out_primary)
        options: list[HotelOption] = []
        for idx, hotel in enumerate(HOTELS):
            copy = hotel.model_copy(update={"check_in": req.check_in, "check_out": req.check_out})
            if req.sold_out_primary and idx == 0:
                copy.available = False
            options.append(copy)
        return {"options": [o.model_dump() for o in options]}


@app.post("/hold")
async def hold_hotel(req: HotelHoldRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("hotel_service.hold") as span:
        span.set_attribute("trip.run_id", req.run_id)
        span.set_attribute("hotel.simulate_failure", req.simulate_hold_failure)

        if req.simulate_hold_failure:
            raise HTTPException(
                status_code=500,
                detail="Simulated Hotel PMS error during hold — triggering atomic rollback of flight hold",
            )

        if req.operation_id in _OPERATIONS:
            return _OPERATIONS[req.operation_id]

        hold_id = f"HTL-HOLD-{req.run_id[-4:].upper()}-V{req.quote_version}"
        record = {
            "hold_id": hold_id,
            "hotel_id": req.hotel_id,
            "status": "held",
            "quote_version": req.quote_version,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _HOLDS[hold_id] = record
        _OPERATIONS[req.operation_id] = record
        return record


@app.post("/confirm")
async def confirm_hotel(req: HotelConfirmOrReleaseRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("hotel_service.confirm") as span:
        span.set_attribute("trip.run_id", req.run_id)
        if req.operation_id in _OPERATIONS:
            return _OPERATIONS[req.operation_id]

        rec = _HOLDS.get(req.hold_id)
        if not rec:
            raise HTTPException(status_code=404, detail=f"Unknown hold_id {req.hold_id}")
        rec["status"] = "confirmed"
        rec["voucher"] = f"VCH-{req.run_id[-4:].upper()}"
        _OPERATIONS[req.operation_id] = dict(rec)
        return _OPERATIONS[req.operation_id]


@app.post("/release")
async def release_hotel(req: HotelConfirmOrReleaseRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("hotel_service.release") as span:
        span.set_attribute("trip.run_id", req.run_id)
        if req.operation_id in _OPERATIONS:
            return _OPERATIONS[req.operation_id]

        rec = _HOLDS.get(req.hold_id, {"hold_id": req.hold_id, "hotel_id": "unknown"})
        rec["status"] = "released"
        _OPERATIONS[req.operation_id] = dict(rec)
        return _OPERATIONS[req.operation_id]
