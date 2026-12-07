"""Optional LiteAPI / Nuitée Hotels v3.0 adapter with automatic fixture fallback.

When `LITEAPI_API_KEY` is blank (or `USE_LIVE_HOTELS=false`), every helper returns
`None` so `hotel-service` uses deterministic Istanbul fixtures with zero setup.
When a free LiteAPI sandbox key (`sand_...` / `sandbox_...`) or live key is supplied,
this adapter searches live rates (`POST /hotels/rates`), locks prices via
`POST /rates/prebook`, confirms via `POST /rates/book`, and cancels via
`PUT /bookings/{bookingId}`, automatically falling back to fixtures on any error.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any

import httpx

from shared.schemas import HotelOption

_DEST_TO_CITY_COUNTRY: dict[str, tuple[str, str]] = {
    "istanbul": ("Istanbul", "TR"),
    "lisbon": ("Lisbon", "PT"),
    "cappadocia": ("Nevsehir", "TR"),
    "antalya": ("Antalya", "TR"),
}

# Stores offer metadata (offer_id, price_usd, name) keyed by hotel_id.
_OFFER_META: dict[str, dict[str, Any]] = {}


def liteapi_provider_mode() -> str:
    """Return active provider mode: `fixture`, `liteapi-sandbox`, or `liteapi-live`."""
    use_live = os.getenv("USE_LIVE_HOTELS", "true").strip().lower() == "true"
    api_key = os.getenv("LITEAPI_API_KEY", "").strip()
    if not (use_live and api_key):
        return "fixture"
    return "liteapi-sandbox" if api_key.lower().startswith("sand") else "liteapi-live"


def _liteapi_base_url() -> str:
    return os.getenv("LITEAPI_BASE_URL", "https://api.liteapi.travel/v3.0").rstrip("/")


def _liteapi_book_url() -> str:
    return os.getenv("LITEAPI_BOOK_URL", "https://book.liteapi.travel/v3.0").rstrip("/")


def _liteapi_headers() -> dict[str, str]:
    api_key = os.getenv("LITEAPI_API_KEY", "").strip()
    return {
        "X-API-Key": api_key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def is_liteapi_hotel(hotel_id: str) -> bool:
    return hotel_id in _OFFER_META


def _calc_nights(check_in: str, check_out: str) -> int:
    try:
        return max(1, (date.fromisoformat(check_out) - date.fromisoformat(check_in)).days)
    except Exception:
        return 3


def _resolve_live_dates(check_in: str, check_out: str) -> tuple[str, str]:
    """Shift past fixture dates into the future (`today + 14d`) for live LiteAPI queries."""
    try:
        cin = date.fromisoformat(check_in)
        cout = date.fromisoformat(check_out)
    except ValueError:
        return check_in, check_out
    nights = max(1, (cout - cin).days)
    if cin <= date.today():
        q_in = date.today() + timedelta(days=14)
        q_out = q_in + timedelta(days=nights)
        return q_in.isoformat(), q_out.isoformat()
    return check_in, check_out


def _extract_offer(item: dict[str, Any]) -> tuple[str, float, str] | None:
    """Extract `(offer_id, price_usd, cancellation_policy)` from a LiteAPI v3.0 hotel item."""
    room_types = item.get("roomTypes") or []
    if room_types:
        rt = room_types[0]
        offer_id = str(rt.get("offerId") or "")
        retail = rt.get("offerRetailRate") or {}
        amount = retail.get("amount")
        if amount is None:
            rates = rt.get("rates") or []
            if rates:
                totals = (rates[0].get("retailRate") or {}).get("total") or []
                if totals:
                    amount = totals[0].get("amount")
        cancel_info = ((rt.get("rates") or [{}])[0].get("cancellationPolicies") or {})
        refundable = cancel_info.get("refundableTag", "RFN")
        policy = "Free cancellation (LiteAPI)" if refundable == "RFN" else "Non-refundable / restricted rate"
        if offer_id and amount is not None:
            return offer_id, round(float(amount), 2), policy
    return None


async def search_liteapi_hotels(
    destination: str,
    check_in: str,
    check_out: str,
) -> tuple[list[HotelOption] | None, str | None]:
    """Search LiteAPI v3.0 `/hotels/rates` and map up to 3 properties to `HotelOption`."""
    mode = liteapi_provider_mode()
    if mode == "fixture":
        return None, None

    city, country = _DEST_TO_CITY_COUNTRY.get(destination.strip().lower(), (destination.strip() or "Istanbul", "TR"))
    nights = _calc_nights(check_in, check_out)
    query_in, query_out = _resolve_live_dates(check_in, check_out)
    payload = {
        "cityName": city,
        "countryCode": country,
        "checkin": query_in,
        "checkout": query_out,
        "occupancies": [{"adults": 1}],
        "currency": "USD",
        "guestNationality": "US",
        "limit": 5,
    }

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{_liteapi_base_url()}/hotels/rates",
                headers=_liteapi_headers(),
                json=payload,
            )
            resp.raise_for_status()
            items = resp.json().get("data", [])
            if not items:
                return None, "LiteAPI returned 0 hotel rates"

            options: list[HotelOption] = []
            for item in items:
                extracted = _extract_offer(item)
                if not extracted:
                    continue
                offer_id, price_usd, policy = extracted
                hotel_id = str(item.get("hotelId") or f"LITE-{len(options) + 1}")
                name = str(item.get("hotelName") or item.get("name") or f"{city} Hotel {hotel_id}")
                neighborhood = str(item.get("address") or item.get("city") or city)
                _OFFER_META[hotel_id] = {
                    "offer_id": offer_id,
                    "price_usd": price_usd,
                    "name": name,
                }
                options.append(
                    HotelOption(
                        hotel_id=hotel_id,
                        name=f"{name} ({mode})",
                        neighborhood=neighborhood,
                        check_in=check_in,
                        check_out=check_out,
                        nights=nights,
                        price_usd=price_usd,
                        available=True,
                        cancellation_policy=policy,
                    )
                )

            if not options:
                return None, "LiteAPI returned no parseable room offers"
            options.sort(key=lambda h: h.price_usd)
            return options[:3], None
    except Exception as exc:
        return None, str(exc)[:140]


async def prebook_liteapi_hotel(hotel_id: str) -> dict[str, Any] | None:
    """Lock live hotel rate and availability via `POST /rates/prebook`."""
    if liteapi_provider_mode() == "fixture":
        return None
    meta = _OFFER_META.get(hotel_id)
    if not meta:
        return None
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{_liteapi_book_url()}/rates/prebook",
                headers=_liteapi_headers(),
                json={"offerId": meta["offer_id"], "usePaymentSdk": False},
            )
            resp.raise_for_status()
            data = resp.json().get("data", {})
            prebook_id = data.get("prebookId")
            if not prebook_id:
                return None
            return {
                "prebook_id": prebook_id,
                "price_usd": data.get("price", meta["price_usd"]),
            }
    except Exception:
        return None


async def book_liteapi_hotel(prebook_id: str, run_id: str, amount: float) -> dict[str, Any] | None:
    """Confirm a prebooked LiteAPI reservation via `POST /rates/book`."""
    if liteapi_provider_mode() == "fixture" or not prebook_id:
        return None
    payload = {
        "prebookId": prebook_id,
        "holder": {
            "firstName": "Leyla",
            "lastName": "Demir",
            "email": "leyla.demir@example.com",
            "phone": "+31201234567",
        },
        "payment": {
            "method": "ACC_CREDIT_CARD",
            "currency": "USD",
            "amount": round(float(amount), 2),
        },
        "clientReference": run_id,
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{_liteapi_book_url()}/rates/book",
                headers=_liteapi_headers(),
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json().get("data", {})
            return {
                "booking_id": data.get("bookingId"),
                "hotel_confirmation_code": data.get("hotelConfirmationCode"),
                "status": data.get("status"),
            }
    except Exception:
        return None


async def cancel_liteapi_booking(booking_id: str) -> dict[str, Any] | None:
    """Best-effort cancellation of a LiteAPI booking via `PUT /bookings/{bookingId}`."""
    if liteapi_provider_mode() == "fixture" or not booking_id:
        return None
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.put(
                f"{_liteapi_book_url()}/bookings/{booking_id}",
                headers=_liteapi_headers(),
                json={},
            )
            resp.raise_for_status()
            return resp.json().get("data", {})
    except Exception:
        return None
