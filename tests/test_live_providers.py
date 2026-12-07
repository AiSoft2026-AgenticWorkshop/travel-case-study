"""Tests for Duffel v2 Flights & LiteAPI v3.0 Hotels adapters with automatic fixture fallback."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            req = httpx.Request("POST", "https://api.example.test")
            resp = httpx.Response(self.status_code, request=req)
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.mark.asyncio
async def test_zero_key_default_uses_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DUFFEL_API_KEY", "")
    monkeypatch.setenv("LITEAPI_API_KEY", "")

    from services.flight_service.main import app as flight_app
    from services.hotel_service.main import app as hotel_app

    async with AsyncClient(transport=ASGITransport(app=flight_app), base_url="http://flight") as fc:
        h = await fc.get("/health")
        assert h.json()["provider_mode"] == "fixture"
        insp = await fc.get("/inspector")
        assert insp.json()["provider_mode"] == "fixture"
        sr = await fc.post("/search", json={"destination": "Istanbul", "departure_date": "2026-05-10"})
        assert sr.status_code == 200
        assert sr.json()["options"][0]["flight_id"] == "IST-TK204"

    async with AsyncClient(transport=ASGITransport(app=hotel_app), base_url="http://hotel") as hc:
        h = await hc.get("/health")
        assert h.json()["provider_mode"] == "fixture"
        insp = await hc.get("/inspector")
        assert insp.json()["provider_mode"] == "fixture"
        sr = await hc.post("/search", json={"destination": "Istanbul"})
        assert sr.status_code == 200
        assert sr.json()["options"][0]["hotel_id"] == "HTL-SULTAN-01"


@pytest.mark.asyncio
async def test_duffel_adapter_search_hold_confirm_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DUFFEL_API_KEY", "duffel_test_fake")
    monkeypatch.setenv("USE_LIVE_FLIGHTS", "true")

    from services.flight_service import providers as fp
    from services.flight_service.main import app as flight_app

    fp._OFFER_META.clear()
    calls: list[str] = []

    class _MockDuffelClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_MockDuffelClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _FakeResponse:
            calls.append(url)
            if url.endswith("/air/offer_requests"):
                return _FakeResponse(
                    200,
                    {
                        "data": {
                            "passengers": [{"id": "pas_123"}],
                            "offers": [
                                {
                                    "id": "off_duffel_1",
                                    "total_amount": "245.50",
                                    "total_currency": "USD",
                                    "owner": {"name": "Duffel Airways", "iata_code": "ZZ"},
                                    "payment_requirements": {"requires_instant_payment": False},
                                    "passengers": [{"id": "pas_123"}],
                                }
                            ],
                        }
                    },
                )
            if url.endswith("/air/orders"):
                assert kwargs["json"]["data"]["type"] == "hold"
                return _FakeResponse(
                    200,
                    {
                        "data": {
                            "id": "ord_duffel_1",
                            "booking_reference": "DFL99Z",
                            "total_amount": "245.50",
                            "total_currency": "USD",
                            "payment_status": {"payment_required_by": "2026-05-09T12:00:00Z"},
                        }
                    },
                )
            if url.endswith("/air/payments"):
                return _FakeResponse(200, {"data": {"id": "pay_duffel_1"}})
            if url.endswith("/air/order_cancellations"):
                return _FakeResponse(200, {"data": {"id": "canc_duffel_1"}})
            if url.endswith("/actions/confirm"):
                return _FakeResponse(200, {"data": {"id": "canc_duffel_1", "confirmed_at": "2026-05-01T00:00:00Z"}})
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(fp.httpx, "AsyncClient", _MockDuffelClient)

    async with AsyncClient(transport=ASGITransport(app=flight_app), base_url="http://flight") as fc:
        sr = await fc.post("/search", json={"destination": "Istanbul", "departure_date": "2026-05-10"})
        assert sr.status_code == 200
        body = sr.json()
        assert body["provider"] == "duffel-sandbox"
        assert body["options"][0]["flight_id"] == "off_duffel_1"
        assert body["options"][0]["price_usd"] == 245.5

        hr = await fc.post(
            "/hold",
            json={"run_id": "run-duffel1", "flight_id": "off_duffel_1", "quote_version": 1, "operation_id": "op-dh-1"},
        )
        assert hr.status_code == 200
        hold = hr.json()
        assert hold["duffel_order_id"] == "ord_duffel_1"
        assert hold["booking_reference"] == "DFL99Z"

        cr = await fc.post(
            "/confirm",
            json={"run_id": "run-duffel1", "hold_id": hold["hold_id"], "operation_id": "op-dc-1"},
        )
        assert cr.status_code == 200
        assert cr.json()["pnr"] == "DFL99Z"
        assert cr.json()["duffel_payment_id"] == "pay_duffel_1"

        rr = await fc.post(
            "/release",
            json={"run_id": "run-duffel1", "hold_id": hold["hold_id"], "operation_id": "op-dr-1"},
        )
        assert rr.status_code == 200
        assert rr.json()["status"] == "released"
        assert rr.json()["duffel_cancellation_id"] == "canc_duffel_1"

    assert len(calls) == 5
    fp._OFFER_META.clear()


@pytest.mark.asyncio
async def test_duffel_error_falls_back_to_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DUFFEL_API_KEY", "duffel_test_fake")
    monkeypatch.setenv("USE_LIVE_FLIGHTS", "true")

    from services.flight_service import providers as fp
    from services.flight_service.main import app as flight_app

    class _ErrClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_ErrClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _FakeResponse:
            return _FakeResponse(500, {"errors": [{"message": "Upstream Duffel 500"}]})

    monkeypatch.setattr(fp.httpx, "AsyncClient", _ErrClient)

    async with AsyncClient(transport=ASGITransport(app=flight_app), base_url="http://flight") as fc:
        sr = await fc.post("/search", json={"destination": "Istanbul", "departure_date": "2026-05-10"})
        assert sr.status_code == 200
        assert sr.json()["options"][0]["flight_id"] == "IST-TK204"
        assert sr.json()["provider"] == "primary-gds-v1"


@pytest.mark.asyncio
async def test_liteapi_adapter_search_prebook_book_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITEAPI_API_KEY", "sand_fake_key")
    monkeypatch.setenv("USE_LIVE_HOTELS", "true")

    from services.hotel_service import providers as hp
    from services.hotel_service.main import app as hotel_app

    hp._OFFER_META.clear()
    calls: list[str] = []

    class _MockLiteApiClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_MockLiteApiClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _FakeResponse:
            calls.append(url)
            if url.endswith("/hotels/rates"):
                return _FakeResponse(
                    200,
                    {
                        "data": [
                            {
                                "hotelId": "lp_ist_01",
                                "hotelName": "Bosphorus Palace Hotel",
                                "address": "Karakoy, Istanbul",
                                "roomTypes": [
                                    {
                                        "offerId": "lite_offer_1",
                                        "offerRetailRate": {"amount": 225.0},
                                        "rates": [{"cancellationPolicies": {"refundableTag": "RFN"}}],
                                    }
                                ],
                            }
                        ]
                    },
                )
            if url.endswith("/rates/prebook"):
                return _FakeResponse(200, {"data": {"prebookId": "pre_lite_1", "price": 225.0}})
            if url.endswith("/rates/book"):
                return _FakeResponse(
                    200,
                    {
                        "data": {
                            "bookingId": "bkg_lite_1",
                            "hotelConfirmationCode": "CONF-IST-77",
                            "status": "CONFIRMED",
                        }
                    },
                )
            raise AssertionError(f"Unexpected POST URL: {url}")

        async def put(self, url: str, **kwargs: Any) -> _FakeResponse:
            calls.append(url)
            if url.endswith("/bookings/bkg_lite_1"):
                return _FakeResponse(200, {"data": {"status": "CANCELLED"}})
            raise AssertionError(f"Unexpected PUT URL: {url}")

    monkeypatch.setattr(hp.httpx, "AsyncClient", _MockLiteApiClient)

    async with AsyncClient(transport=ASGITransport(app=hotel_app), base_url="http://hotel") as hc:
        sr = await hc.post(
            "/search",
            json={"destination": "Istanbul", "check_in": "2026-05-10", "check_out": "2026-05-13"},
        )
        assert sr.status_code == 200
        opts = sr.json()["options"]
        assert opts[0]["hotel_id"] == "lp_ist_01"
        assert opts[0]["price_usd"] == 225.0

        hr = await hc.post(
            "/hold",
            json={"run_id": "run-lite1", "hotel_id": "lp_ist_01", "quote_version": 1, "operation_id": "op-lh-1"},
        )
        assert hr.status_code == 200
        hold = hr.json()
        assert hold["liteapi_prebook_id"] == "pre_lite_1"

        cr = await hc.post(
            "/confirm",
            json={"run_id": "run-lite1", "hold_id": hold["hold_id"], "operation_id": "op-lc-1"},
        )
        assert cr.status_code == 200
        assert cr.json()["voucher"] == "CONF-IST-77"
        assert cr.json()["liteapi_booking_id"] == "bkg_lite_1"

        rr = await hc.post(
            "/release",
            json={"run_id": "run-lite1", "hold_id": hold["hold_id"], "operation_id": "op-lr-1"},
        )
        assert rr.status_code == 200
        assert rr.json()["status"] == "released"
        assert rr.json()["liteapi_cancellation"] == "CANCELLED"

    assert len(calls) == 4
    hp._OFFER_META.clear()


@pytest.mark.asyncio
async def test_liteapi_error_falls_back_to_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITEAPI_API_KEY", "sand_fake_key")
    monkeypatch.setenv("USE_LIVE_HOTELS", "true")

    from services.hotel_service import providers as hp
    from services.hotel_service.main import app as hotel_app

    class _ErrClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_ErrClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _FakeResponse:
            return _FakeResponse(500, {"error": {"message": "Upstream LiteAPI 500"}})

    monkeypatch.setattr(hp.httpx, "AsyncClient", _ErrClient)

    async with AsyncClient(transport=ASGITransport(app=hotel_app), base_url="http://hotel") as hc:
        sr = await hc.post("/search", json={"destination": "Istanbul"})
        assert sr.status_code == 200
        assert sr.json()["options"][0]["hotel_id"] == "HTL-SULTAN-01"


def test_resolve_live_dates_shifts_past_dates_preserving_duration() -> None:
    from datetime import date

    from services.flight_service.providers import _resolve_live_dates as flight_dates
    from services.hotel_service.providers import _resolve_live_dates as hotel_dates

    for resolver in (flight_dates, hotel_dates):
        q_in, q_out = resolver("2020-01-10", "2020-01-13")
        d_in, d_out = date.fromisoformat(q_in), date.fromisoformat(q_out)
        assert d_in > date.today()
        assert (d_out - d_in).days == 3

        fut_in, fut_out = resolver("2099-05-10", "2099-05-13")
        assert (fut_in, fut_out) == ("2099-05-10", "2099-05-13")
