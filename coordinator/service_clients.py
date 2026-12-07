"""Async Microservice Clients with W3C OpenTelemetry Header Propagation (Pillar 3).

Supports two seamless modes controlled by `SERVICE_MODE` in `.env`:
- `local`: Uses `httpx.ASGITransport` to call the exact FastAPI service apps in-process.
           Ideal for beginners running without Docker and for fast `pytest` runs.
- `http`:  Uses real HTTP over Docker's isolated bridge network (`flight-service:8001`,
           `hotel-service:8002`, `guide-weather-service:8003`).

Learn more in the educational guide:
  docs/03-isolation-docker.md
"""

from __future__ import annotations

from typing import Any

import httpx

from coordinator.config import settings
from shared.telemetry import inject_trace_headers


def _build_client(base_url: str, local_app_import: str) -> httpx.AsyncClient:
    timeout = httpx.Timeout(settings.request_timeout_seconds)
    if settings.service_mode == "http":
        return httpx.AsyncClient(base_url=base_url, timeout=timeout)

    module_path, attr = local_app_import.split(":")
    mod = __import__(module_path, fromlist=[attr])
    asgi_app = getattr(mod, attr)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=asgi_app),
        base_url="http://local-service",
        timeout=timeout,
    )


class FlightClient:
    async def _post(self, path: str, json_body: dict[str, Any], run_id: str) -> dict[str, Any]:
        headers = inject_trace_headers({"x-trip-run-id": run_id})
        async with _build_client(settings.flight_service_url, "services.flight_service.main:app") as client:
            resp = await client.post(path, json=json_body, headers=headers)
            resp.raise_for_status()
            return resp.json()

    async def _get(self, path: str, run_id: str) -> dict[str, Any]:
        headers = inject_trace_headers({"x-trip-run-id": run_id})
        async with _build_client(settings.flight_service_url, "services.flight_service.main:app") as client:
            resp = await client.get(path, headers=headers)
            resp.raise_for_status()
            return resp.json()

    async def search(self, *, run_id: str, destination: str, departure_date: str, fault_mode: str, attempt: int) -> dict[str, Any]:
        return await self._post(
            "/search",
            {
                "destination": destination,
                "departure_date": departure_date,
                "fault_mode": fault_mode,
                "attempt": attempt,
            },
            run_id,
        )

    async def hold(self, *, run_id: str, flight_id: str, quote_version: int, operation_id: str) -> dict[str, Any]:
        return await self._post(
            "/hold",
            {"run_id": run_id, "flight_id": flight_id, "quote_version": quote_version, "operation_id": operation_id},
            run_id,
        )

    async def confirm(self, *, run_id: str, hold_id: str, operation_id: str) -> dict[str, Any]:
        return await self._post(
            "/confirm", {"run_id": run_id, "hold_id": hold_id, "operation_id": operation_id}, run_id
        )

    async def release(self, *, run_id: str, hold_id: str, operation_id: str) -> dict[str, Any]:
        return await self._post(
            "/release", {"run_id": run_id, "hold_id": hold_id, "operation_id": operation_id}, run_id
        )

    async def a2a_agent_card(self, *, run_id: str) -> dict[str, Any]:
        return await self._get("/.well-known/agent.json", run_id)

    async def a2a_submit_task(self, *, run_id: str, task_id: str, scenario: str) -> dict[str, Any]:
        return await self._post(
            "/a2a/tasks",
            {"task_id": task_id, "skill": "quote_replacement", "affected_flight_id": "IST-TK204", "scenario": scenario},
            run_id,
        )


class HotelClient:
    async def _post(self, path: str, json_body: dict[str, Any], run_id: str) -> dict[str, Any]:
        headers = inject_trace_headers({"x-trip-run-id": run_id})
        async with _build_client(settings.hotel_service_url, "services.hotel_service.main:app") as client:
            resp = await client.post(path, json=json_body, headers=headers)
            resp.raise_for_status()
            return resp.json()

    async def search(self, *, run_id: str, destination: str, check_in: str, check_out: str, sold_out_primary: bool) -> dict[str, Any]:
        return await self._post(
            "/search",
            {
                "destination": destination,
                "check_in": check_in,
                "check_out": check_out,
                "sold_out_primary": sold_out_primary,
            },
            run_id,
        )

    async def hold(
        self,
        *,
        run_id: str,
        hotel_id: str,
        quote_version: int,
        operation_id: str,
        simulate_hold_failure: bool = False,
    ) -> dict[str, Any]:
        return await self._post(
            "/hold",
            {
                "run_id": run_id,
                "hotel_id": hotel_id,
                "quote_version": quote_version,
                "operation_id": operation_id,
                "simulate_hold_failure": simulate_hold_failure,
            },
            run_id,
        )

    async def confirm(self, *, run_id: str, hold_id: str, operation_id: str) -> dict[str, Any]:
        return await self._post(
            "/confirm", {"run_id": run_id, "hold_id": hold_id, "operation_id": operation_id}, run_id
        )

    async def release(self, *, run_id: str, hold_id: str, operation_id: str) -> dict[str, Any]:
        return await self._post(
            "/release", {"run_id": run_id, "hold_id": hold_id, "operation_id": operation_id}, run_id
        )


class GuideWeatherClient:
    async def _post(self, path: str, json_body: dict[str, Any], run_id: str) -> dict[str, Any]:
        headers = inject_trace_headers({"x-trip-run-id": run_id})
        async with _build_client(
            settings.guide_weather_service_url, "services.guide_weather_service.main:app"
        ) as client:
            resp = await client.post(path, json=json_body, headers=headers)
            resp.raise_for_status()
            return resp.json()

    async def get_weather(self, *, run_id: str, destination: str, simulate_failure: bool = False) -> dict[str, Any]:
        return await self._post(
            "/weather", {"destination": destination, "simulate_failure": simulate_failure}, run_id
        )

    async def rag_search(self, *, run_id: str, query: str, top_k: int = 3) -> dict[str, Any]:
        return await self._post("/rag/search", {"query": query, "top_k": top_k}, run_id)

    async def mcp_call(self, *, run_id: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._post(
            "/mcp", {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, run_id
        )


flight_client = FlightClient()
hotel_client = HotelClient()
guide_client = GuideWeatherClient()
