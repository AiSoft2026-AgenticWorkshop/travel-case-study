"""Tests for Dashboard HTML, Health endpoint, and Live SSE Streaming."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_dashboard_and_health_endpoints(client: AsyncClient) -> None:
    r_ui = await client.get("/")
    assert r_ui.status_code == 200
    assert "Istanbul Trip" in r_ui.text

    r_h = await client.get("/api/health")
    assert r_h.status_code == 200
    body = r_h.json()
    assert body["status"] == "ok"
    assert body["service_mode"] == "local"


@pytest.mark.asyncio
async def test_sse_stream_replays_events_and_spans(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"use_cache": False})
    run_id = r1.json()["run_id"]
    await client.post(f"/api/runs/{run_id}/resume", json={"action": "reject_quote"})

    async with client.stream("GET", f"/api/runs/{run_id}/stream") as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]
        collected = []
        async for chunk in resp.aiter_text():
            collected.append(chunk)
            if "event: snapshot" in "".join(collected):
                break
        text = "".join(collected)
        assert "event: step_logged" in text
        assert "event: otel_span" in text
        assert "event: snapshot" in text
