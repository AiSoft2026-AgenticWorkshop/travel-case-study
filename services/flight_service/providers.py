"""Optional Duffel Flights API v2 adapter with automatic fixture fallback.

When `DUFFEL_API_KEY` is blank (or `USE_LIVE_FLIGHTS=false`), every helper returns
`None` so `flight-service` uses deterministic Istanbul fixtures with zero setup.
When a free Duffel sandbox token (`duffel_test_...`) or live token is supplied,
this adapter searches real offers, places hold orders (`type="hold"`), fulfills
hold payments (`/air/payments`), and cancels released holds (`/air/order_cancellations`),
automatically falling back to fixtures if any live call fails or times out.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any

import httpx

from shared.schemas import FlightOption

_DEST_TO_IATA: dict[str, str] = {
    "istanbul": "IST",
    "lisbon": "LIS",
    "cappadocia": "ASR",
    "antalya": "AYT",
}

# Stores offer metadata (passenger ID, total amount, currency, hold eligibility) keyed by offer ID.
_OFFER_META: dict[str, dict[str, Any]] = {}


def duffel_provider_mode() -> str:
    """Return active provider mode: `fixture`, `duffel-sandbox`, or `duffel-live`."""
    use_live = os.getenv("USE_LIVE_FLIGHTS", "true").strip().lower() == "true"
    api_key = os.getenv("DUFFEL_API_KEY", "").strip()
    if not (use_live and api_key):
        return "fixture"
    return "duffel-sandbox" if api_key.startswith("duffel_test_") else "duffel-live"


def _duffel_base_url() -> str:
    return os.getenv("DUFFEL_BASE_URL", "https://api.duffel.com").rstrip("/")


def _duffel_headers() -> dict[str, str]:
    api_key = os.getenv("DUFFEL_API_KEY", "").strip()
    return {
        "Authorization": f"Bearer {api_key}",
        "Duffel-Version": "v2",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def is_duffel_offer(flight_id: str) -> bool:
    return flight_id in _OFFER_META


def _resolve_live_dates(departure_date: str, return_date: str) -> tuple[str, str]:
    """Shift past fixture dates into the future (`today + 14d`) for live Duffel queries."""
    try:
        dep = date.fromisoformat(departure_date)
        ret = date.fromisoformat(return_date)
    except ValueError:
        return departure_date, return_date
    trip_days = max(1, (ret - dep).days)
    if dep <= date.today():
        q_dep = date.today() + timedelta(days=14)
        q_ret = q_dep + timedelta(days=trip_days)
        return q_dep.isoformat(), q_ret.isoformat()
    return departure_date, return_date


async def search_duffel_flights(
    destination: str,
    departure_date: str,
    return_date: str = "2026-05-13",
) -> tuple[list[FlightOption] | None, str | None]:
    """Search Duffel v2 `/air/offer_requests` and map up to 3 offers to `FlightOption`."""
    mode = duffel_provider_mode()
    if mode == "fixture":
        return None, None

    origin_iata = os.getenv("DUFFEL_ORIGIN_IATA", "AMS").strip().upper() or "AMS"
    dest_iata = _DEST_TO_IATA.get(destination.strip().lower(), "IST")
    query_dep, query_ret = _resolve_live_dates(departure_date, return_date)
    date_note = f", live_dates={query_dep}..{query_ret}" if query_dep != departure_date else ""
    payload = {
        "data": {
            "slices": [
                {"origin": origin_iata, "destination": dest_iata, "departure_date": query_dep},
                {"origin": dest_iata, "destination": origin_iata, "departure_date": query_ret},
            ],
            "passengers": [{"type": "adult"}],
            "cabin_class": "economy",
        }
    }

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{_duffel_base_url()}/air/offer_requests",
                params={"return_offers": "true"},
                headers=_duffel_headers(),
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json().get("data", {})
            raw_offers = data.get("offers", [])
            if not raw_offers:
                return None, "Duffel returned 0 offers"

            # Prefer Duffel sandbox carrier ("ZZ") + hold-eligible offers first, then lowest price
            raw_offers.sort(
                key=lambda o: (
                    (o.get("owner") or {}).get("iata_code") != "ZZ",
                    bool(o.get("payment_requirements", {}).get("requires_instant_payment", True)),
                    float(o.get("total_amount", 999999)),
                )
            )
            options: list[FlightOption] = []
            for offer in raw_offers[:3]:
                offer_id = str(offer["id"])
                owner = offer.get("owner") or {}
                airline_name = owner.get("name") or owner.get("iata_code") or "Duffel Carrier"
                price = round(float(offer["total_amount"]), 2)
                currency = str(offer.get("total_currency", "USD"))
                requires_instant = bool(
                    offer.get("payment_requirements", {}).get("requires_instant_payment", False)
                )
                passengers = offer.get("passengers") or data.get("passengers") or []
                passenger_id = passengers[0]["id"] if passengers and "id" in passengers[0] else "pas_0"

                _OFFER_META[offer_id] = {
                    "passenger_id": passenger_id,
                    "total_amount": str(offer["total_amount"]),
                    "total_currency": currency,
                    "requires_instant_payment": requires_instant,
                }
                options.append(
                    FlightOption(
                        flight_id=offer_id,
                        airline=airline_name,
                        route=f"{origin_iata} -> {dest_iata} -> {origin_iata}",
                        departure_date=departure_date,
                        return_date=return_date,
                        arrival_date=departure_date,
                        price_usd=price,
                        refundable=not requires_instant,
                        fare_terms=(
                            f"Duffel {mode} ({currency} {offer['total_amount']}, "
                            f"{'hold-eligible' if not requires_instant else 'instant-pay'}{date_note})"
                        ),
                        provider=mode,
                    )
                )
            return options, None
    except Exception as exc:
        return None, str(exc)[:140]


async def create_duffel_hold(flight_id: str, run_id: str) -> dict[str, Any] | None:
    """Create a hold order (`type="hold"`) in Duffel v2 when offer supports deferred payment."""
    if duffel_provider_mode() == "fixture":
        return None
    meta = _OFFER_META.get(flight_id)
    if not meta or meta.get("requires_instant_payment"):
        return None

    payload = {
        "data": {
            "type": "hold",
            "selected_offers": [flight_id],
            "passengers": [
                {
                    "id": meta["passenger_id"],
                    "title": "ms",
                    "given_name": "Leyla",
                    "family_name": "Demir",
                    "gender": "f",
                    "born_on": "1994-05-10",
                    "email": "leyla.demir@example.com",
                    "phone_number": "+31201234567",
                }
            ],
            "metadata": {"run_id": run_id},
        }
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{_duffel_base_url()}/air/orders",
                headers=_duffel_headers(),
                json=payload,
            )
            resp.raise_for_status()
            order = resp.json().get("data", {})
            return {
                "order_id": order.get("id"),
                "booking_reference": order.get("booking_reference"),
                "total_amount": order.get("total_amount", meta["total_amount"]),
                "total_currency": order.get("total_currency", meta["total_currency"]),
                "payment_required_by": order.get("payment_status", {}).get("payment_required_by"),
            }
    except Exception:
        return None


async def confirm_duffel_order(order_id: str, total_amount: str, total_currency: str) -> dict[str, Any] | None:
    """Pay for a previously held Duffel v2 order via `POST /air/payments`."""
    if duffel_provider_mode() == "fixture" or not order_id:
        return None
    payload = {
        "data": {
            "order_id": order_id,
            "payment": {
                "type": "balance",
                "amount": str(total_amount),
                "currency": total_currency,
            },
        }
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{_duffel_base_url()}/air/payments",
                headers=_duffel_headers(),
                json=payload,
            )
            resp.raise_for_status()
            return resp.json().get("data", {})
    except Exception:
        return None


async def cancel_duffel_order(order_id: str) -> dict[str, Any] | None:
    """Best-effort 2-step Duffel v2 order cancellation quote + confirm."""
    if duffel_provider_mode() == "fixture" or not order_id:
        return None
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            q_resp = await client.post(
                f"{_duffel_base_url()}/air/order_cancellations",
                headers=_duffel_headers(),
                json={"data": {"order_id": order_id}},
            )
            q_resp.raise_for_status()
            cancel_id = q_resp.json().get("data", {}).get("id")
            if not cancel_id:
                return None
            c_resp = await client.post(
                f"{_duffel_base_url()}/air/order_cancellations/{cancel_id}/actions/confirm",
                headers=_duffel_headers(),
                json={},
            )
            c_resp.raise_for_status()
            return c_resp.json().get("data", {})
    except Exception:
        return None
