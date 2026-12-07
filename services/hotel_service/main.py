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
from collections import deque
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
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
from shared.service_ui import render_service_console
from shared.telemetry import get_tracer, install_fastapi_tracing_middleware, setup_telemetry

SERVICE_NAME = "hotel-service"
setup_telemetry(SERVICE_NAME)

app = FastAPI(title="Istanbul Hotel Service", version="1.0.0")
install_fastapi_tracing_middleware(app, SERVICE_NAME)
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
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "hotel_service.search")
        span.set_attribute("input.value", f"dest={req.destination}, sold_out_primary={req.sold_out_primary}")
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
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "hotel_service.hold")
        span.set_attribute("input.value", f"run_id={req.run_id}, hotel={req.hotel_id}, sim_fail={req.simulate_hold_failure}")
        span.set_attribute("trip.run_id", req.run_id)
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
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "hotel_service.confirm")
        span.set_attribute("input.value", f"run_id={req.run_id}, hold_id={req.hold_id}")
        span.set_attribute("trip.run_id", req.run_id)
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
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "hotel_service.release")
        span.set_attribute("input.value", f"run_id={req.run_id}, hold_id={req.hold_id}")
        span.set_attribute("trip.run_id", req.run_id)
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


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def hotel_inspector_ui() -> HTMLResponse:
    body = """
    <div class="kpi-grid" id="kpis"></div>

    <div class="grid-2">
      <div class="card">
        <h2>Container-Local Hotel Holds &amp; Rollback Monitor</h2>
        <p class="muted">Owned exclusively by <span class="mono">hotel-service</span> RAM. During a simulated 500 failure, no hotel hold is created and the flight hold on <span class="mono">:8001</span> is rolled back to <span class="pill err">released</span>.</p>
        <table>
          <thead><tr><th>Hold ID</th><th>Hotel</th><th>Status</th><th>Voucher</th><th>Ver</th></tr></thead>
          <tbody id="holds-body"><tr><td colspan="5" class="muted">No holds yet.</td></tr></tbody>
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

    <div class="card">
      <h2>Hotel Inventory Catalog</h2>
      <table>
        <thead><tr><th>Hotel ID</th><th>Name</th><th>Neighborhood</th><th>Nights</th><th>Price</th><th>Cancellation Policy</th></tr></thead>
        <tbody id="hotels-body"></tbody>
      </table>
    </div>
    """
    script = """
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
          ['Hotels in Catalog', c.hotels_count],
          ['Active Holds', c.active_holds],
          ['Confirmed Vouchers', c.confirmed_holds],
          ['Released / Rolled Back', c.released_holds],
          ['Simulated 500s', c.simulated_failures],
          ['Idempotent Ops', c.operations_count],
        ].map(([k, v]) => `<div class="kpi"><div class="kpi-label">${escapeHtml(k)}</div><div class="kpi-val" style="font-size:${typeof v === 'string' ? '16px' : '22px'};">${escapeHtml(v)}</div></div>`).join('');

        document.getElementById('holds-body').innerHTML = data.holds.length
          ? data.holds.map(h => `<tr>
              <td class="mono">${escapeHtml(h.hold_id)}</td>
              <td class="mono">${escapeHtml(h.hotel_id)}</td>
              <td>${statusPill(h.status)}</td>
              <td class="mono">${escapeHtml(h.voucher || '-')}</td>
              <td>v${escapeHtml(h.quote_version || '-')}</td>
            </tr>`).join('')
          : '<tr><td colspan="5" class="muted">No holds yet. Run a trip from Coordinator (:8000).</td></tr>';

        document.getElementById('hotels-body').innerHTML = data.hotels.map(h => `<tr>
          <td class="mono">${escapeHtml(h.hotel_id)}</td>
          <td>${escapeHtml(h.name)}</td>
          <td>${escapeHtml(h.neighborhood)}</td>
          <td>${escapeHtml(h.nights)}</td>
          <td class="mono">$${escapeHtml(h.price_usd)}</td>
          <td>${escapeHtml(h.cancellation_policy)}</td>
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
            title="Hotel Inventory & Atomic Rollback Microservice",
            subtitle="Isolated hotel PMS inventory, sold-out fallback, idempotent holds, and 500 rollback hook",
            service_name=SERVICE_NAME,
            port=8002,
            pillar_badge="Pillar 3 & 5 · Isolation & Rollback",
            body_html=body,
            script_js=script,
        )
    )
