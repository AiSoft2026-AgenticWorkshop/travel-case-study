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

import json
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from services.hotel_service.providers import (
    book_liteapi_hotel,
    cancel_liteapi_booking,
    is_liteapi_hotel,
    liteapi_provider_mode,
    prebook_liteapi_hotel,
    search_liteapi_hotels,
)
from shared.schemas import HotelOption
from shared.telemetry import create_fastapi_app, get_tracer, tag_span

SERVICE_NAME = "hotel-service"
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(SERVICE_NAME)

app = create_fastapi_app(SERVICE_NAME, title="Istanbul Hotel Service", version="1.0.0")
tracer = get_tracer(__name__, service_name=SERVICE_NAME)

_HOLDS: dict[str, dict[str, Any]] = {}
_OPERATIONS: dict[str, dict[str, Any]] = {}
_RECENT_EVENTS: deque[dict[str, Any]] = deque(maxlen=40)
_SIMULATED_FAILURES = 0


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
    log_fn("[hotel-service] %s: %s", kind, detail)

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
    return {"status": "ok", "service": SERVICE_NAME, "provider_mode": liteapi_provider_mode()}


@app.post("/search")
async def search_hotels(req: HotelSearchRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("hotel_service.search") as span:
        tag_span(
            span,
            kind="TOOL",
            tags=["microservice:hotel-service", "hotels", liteapi_provider_mode()],
            input_value=f"dest={req.destination}, sold_out_primary={req.sold_out_primary}",
        )
        span.set_attribute("tool.name", "hotel_service.search")
        span.set_attribute("hotel.destination", req.destination)
        span.set_attribute("hotel.sold_out_primary", req.sold_out_primary)

        live, fallback_reason = await search_liteapi_hotels(req.destination, req.check_in, req.check_out)
        if fallback_reason:
            span.set_attribute("provider.fallback_reason", fallback_reason)
            _record_event("search", f"LiteAPI fallback -> fixtures ({fallback_reason})", status="wait")

        source_hotels = live or HOTELS
        options: list[HotelOption] = []
        for idx, hotel in enumerate(source_hotels):
            copy = hotel.model_copy(update={"check_in": req.check_in, "check_out": req.check_out})
            if req.sold_out_primary and idx == 0:
                copy.available = False
            options.append(copy)
        span.set_attribute("output.value", f"{sum(1 for o in options if o.available)}/{len(options)} available")
        _record_event(
            "search",
            f"Searched {req.destination} via {liteapi_provider_mode() if live else 'fixture'} ({'primary sold out -> fallback' if req.sold_out_primary else 'all available'})",
            status="edit" if req.sold_out_primary else "ok",
        )
        return {"options": [o.model_dump() for o in options]}


@app.post("/hold")
async def hold_hotel(req: HotelHoldRequest) -> dict[str, Any]:
    global _SIMULATED_FAILURES
    with tracer.start_as_current_span("hotel_service.hold") as span:
        tag_span(
            span,
            kind="TOOL",
            tags=["microservice:hotel-service", "hotels", "hold"],
            session_id=req.run_id,
            input_value=f"run_id={req.run_id}, hotel={req.hotel_id}, sim_fail={req.simulate_hold_failure}",
        )
        span.set_attribute("tool.name", "hotel_service.hold")
        span.set_attribute("hotel.simulate_failure", req.simulate_hold_failure)

        if req.simulate_hold_failure:
            _SIMULATED_FAILURES += 1
            _record_event(
                "hold_failure",
                f"HTTP 500 simulated on {req.hotel_id} for {req.run_id} -> atomic rollback triggered",
                status="err",
            )
            raise HTTPException(
                status_code=500,
                detail="Simulated Hotel PMS error during hold — triggering atomic rollback of flight hold",
            )

        if req.operation_id in _OPERATIONS:
            _record_event("hold", f"Idempotent replay for op {req.operation_id}", status="edit")
            return _OPERATIONS[req.operation_id]

        hold_id = f"HTL-HOLD-{req.run_id[-4:].upper()}-V{req.quote_version}"
        record: dict[str, Any] = {
            "hold_id": hold_id,
            "run_id": req.run_id,
            "hotel_id": req.hotel_id,
            "status": "held",
            "quote_version": req.quote_version,
            "provider_mode": liteapi_provider_mode(),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        if is_liteapi_hotel(req.hotel_id):
            prebook = await prebook_liteapi_hotel(req.hotel_id)
            if prebook:
                record["liteapi_prebook_id"] = prebook["prebook_id"]
                record["prebook_price_usd"] = prebook["price_usd"]

        _HOLDS[hold_id] = record
        _OPERATIONS[req.operation_id] = record
        span.set_attribute("output.value", json.dumps(record))
        _record_event("hold", f"Created {hold_id} for {req.hotel_id} (v{req.quote_version})", status="wait")
        return record


@app.post("/confirm")
async def confirm_hotel(req: HotelConfirmOrReleaseRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("hotel_service.confirm") as span:
        tag_span(
            span,
            kind="TOOL",
            tags=["microservice:hotel-service", "hotels", "confirm"],
            session_id=req.run_id,
            input_value=f"run_id={req.run_id}, hold_id={req.hold_id}",
        )
        span.set_attribute("tool.name", "hotel_service.confirm")
        if req.operation_id in _OPERATIONS:
            _record_event("confirm", f"Idempotent replay for op {req.operation_id}", status="edit")
            return _OPERATIONS[req.operation_id]

        rec = _HOLDS.get(req.hold_id)
        if not rec:
            raise HTTPException(status_code=404, detail=f"Unknown hold_id {req.hold_id}")
        voucher_code: str | None = None
        if rec.get("liteapi_prebook_id"):
            booked = await book_liteapi_hotel(
                rec["liteapi_prebook_id"],
                req.run_id,
                float(rec.get("prebook_price_usd", 240.0)),
            )
            if booked:
                rec["liteapi_booking_id"] = booked.get("booking_id")
                voucher_code = booked.get("hotel_confirmation_code") or booked.get("booking_id")
        rec["status"] = "confirmed"
        rec["voucher"] = voucher_code or f"VCH-{req.run_id[-4:].upper()}"
        _OPERATIONS[req.operation_id] = dict(rec)
        span.set_attribute("output.value", json.dumps(_OPERATIONS[req.operation_id]))
        _record_event("confirm", f"Confirmed {req.hold_id} -> Voucher {rec['voucher']}", status="ok")
        return _OPERATIONS[req.operation_id]


@app.post("/release")
async def release_hotel(req: HotelConfirmOrReleaseRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("hotel_service.release") as span:
        tag_span(
            span,
            kind="TOOL",
            tags=["microservice:hotel-service", "hotels", "release"],
            session_id=req.run_id,
            input_value=f"run_id={req.run_id}, hold_id={req.hold_id}",
        )
        span.set_attribute("tool.name", "hotel_service.release")
        if req.operation_id in _OPERATIONS:
            _record_event("release", f"Idempotent replay for op {req.operation_id}", status="edit")
            return _OPERATIONS[req.operation_id]

        rec = _HOLDS.get(req.hold_id, {"hold_id": req.hold_id, "run_id": req.run_id, "hotel_id": "unknown"})
        if rec.get("liteapi_booking_id"):
            cancelled = await cancel_liteapi_booking(rec["liteapi_booking_id"])
            if cancelled:
                rec["liteapi_cancellation"] = cancelled.get("status", "cancelled")
        rec["status"] = "released"
        _HOLDS[req.hold_id] = rec
        _OPERATIONS[req.operation_id] = dict(rec)
        span.set_attribute("output.value", json.dumps(_OPERATIONS[req.operation_id]))
        _record_event("release", f"Released/rolled back {req.hold_id}", status="err")
        return _OPERATIONS[req.operation_id]


@app.get("/inspector")
async def inspector_state() -> dict[str, Any]:
    """Live container-local state for the Hotel Service Inspector UI."""
    holds = list(_HOLDS.values())
    ops = [
        {"operation_id": op_id, **payload}
        for op_id, payload in list(_OPERATIONS.items())[-25:]
    ]
    return {
        "service": SERVICE_NAME,
        "port": 8002,
        "provider_mode": liteapi_provider_mode(),
        "counts": {
            "hotels_count": len(HOTELS),
            "active_holds": sum(1 for h in holds if h.get("status") == "held"),
            "confirmed_holds": sum(1 for h in holds if h.get("status") == "confirmed"),
            "released_holds": sum(1 for h in holds if h.get("status") == "released"),
            "simulated_failures": _SIMULATED_FAILURES,
            "operations_count": len(_OPERATIONS),
        },
        "hotels": [h.model_dump() for h in HOTELS],
        "holds": list(reversed(holds)),
        "operations": list(reversed(ops)),
        "recent_events": list(_RECENT_EVENTS),
    }


@app.get("/", include_in_schema=False)
async def root_to_swagger() -> RedirectResponse:
    """Redirect service root to FastAPI interactive Swagger UI (`/docs`)."""
    return RedirectResponse(url="/docs")
