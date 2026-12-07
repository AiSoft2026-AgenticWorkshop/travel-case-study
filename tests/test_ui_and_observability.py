"""Tests for per-service Inspector UIs, Arize Phoenix OpenInference attributes, Mermaid graph, and LangGraph Studio."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.mark.asyncio
async def test_microservice_inspector_uis_and_live_state() -> None:
    from services.flight_service.main import app as flight_app
    from services.guide_weather_service.main import app as guide_app
    from services.hotel_service.main import app as hotel_app

    async with AsyncClient(transport=ASGITransport(app=flight_app), base_url="http://flight") as fc:
        r_root = await fc.get("/", follow_redirects=False)
        assert r_root.status_code == 307
        assert r_root.headers["location"] == "/docs"
        r_docs = await fc.get("/docs")
        assert r_docs.status_code == 200
        assert "Swagger UI" in r_docs.text

        r_a2a = await fc.post(
            "/a2a/tasks",
            json={"task_id": "TEST-A2A-1", "affected_flight_id": "IST-TK204", "scenario": "affordable_15"},
        )
        assert r_a2a.status_code == 200

        r_insp = await fc.get("/inspector")
        assert r_insp.status_code == 200
        body = r_insp.json()
        assert body["service"] == "flight-service"
        assert body["counts"]["a2a_tasks_count"] >= 1
        assert body["agent_card"]["agent_id"] == "a2a://anatolia-sky-rebooker"

    async with AsyncClient(transport=ASGITransport(app=hotel_app), base_url="http://hotel") as hc:
        r_root = await hc.get("/", follow_redirects=False)
        assert r_root.status_code == 307
        assert r_root.headers["location"] == "/docs"
        r_docs = await hc.get("/docs")
        assert r_docs.status_code == 200
        assert "Swagger UI" in r_docs.text

        r_insp = await hc.get("/inspector")
        assert r_insp.status_code == 200
        body = r_insp.json()
        assert body["service"] == "hotel-service"
        assert body["counts"]["hotels_count"] == 3

    async with AsyncClient(transport=ASGITransport(app=guide_app), base_url="http://guide") as gc:
        r_root = await gc.get("/", follow_redirects=False)
        assert r_root.status_code == 307
        assert r_root.headers["location"] == "/docs"
        r_docs = await gc.get("/docs")
        assert r_docs.status_code == 200
        assert "Swagger UI" in r_docs.text

        r_rag = await gc.post("/rag/search", json={"query": "baggage allowance", "top_k": 2})
        assert r_rag.status_code == 200

        r_insp = await gc.get("/inspector")
        assert r_insp.status_code == 200
        body = r_insp.json()
        assert body["service"] == "guide-weather-service"
        assert body["counts"]["policies_indexed"] == 5
        assert all("README" not in p["doc_id"].upper() for p in body["policies"])
        assert body["counts"]["rag_searches"] >= 1


@pytest.mark.asyncio
async def test_coordinator_health_links_and_mermaid_graph(client: AsyncClient) -> None:
    r_h = await client.get("/api/health")
    assert r_h.status_code == 200
    h = r_h.json()
    assert "phoenix_ui_url" in h
    assert set(h["ui_links"].keys()) >= {"jaeger", "phoenix", "redis", "dozzle", "flight", "hotel", "guide", "langgraph_studio", "duffel"}

    r_m = await client.get("/api/graph/mermaid")
    assert r_m.status_code == 200
    m = r_m.json()
    assert "mermaid" in m
    for expected_node in ("intake", "search_flights", "quote_and_budget", "replan_flight"):
        assert expected_node in m["mermaid"]
        assert expected_node in m["nodes"]


@pytest.mark.asyncio
async def test_openinference_span_attributes_recorded(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"use_cache": False})
    assert r1.status_code == 200
    body1 = r1.json()
    run_id = body1["run_id"]
    quote_version = body1["quote"]["version"]

    r2 = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "approve_quote", "payload": {"quote_version": quote_version}},
    )
    assert r2.status_code == 200

    r_trace = await client.get(f"/api/runs/{run_id}/trace")
    assert r_trace.status_code == 200
    trace_body = r_trace.json()
    assert "phoenix_ui_url" in trace_body
    spans = trace_body["spans"]
    assert spans

    # Zero unknown/missing kinds and zero FastAPI internal spans
    assert all(s["attributes"].get("openinference.span.kind") for s in spans)
    assert not any(
        s["name"] in {"fastapi.dependencies", "fastapi.endpoint", "fastapi.serialization"}
        for s in spans
    )

    kinds = {s["attributes"].get("openinference.span.kind") for s in spans}
    assert {"AGENT", "CHAIN", "GUARDRAIL", "EVALUATOR", "LLM", "RETRIEVER", "TOOL"}.issubset(kinds)

    llm_spans = [s for s in spans if s["attributes"].get("openinference.span.kind") == "LLM"]
    assert llm_spans
    assert llm_spans[0]["attributes"].get("llm.model_name")
    assert llm_spans[0]["attributes"].get("llm.token_count.total", 0) > 0
    assert llm_spans[0]["attributes"].get("tag.tags")

    rag_spans = [s for s in spans if s["attributes"].get("openinference.span.kind") == "RETRIEVER"]
    assert rag_spans
    assert rag_spans[0]["attributes"].get("retrieval.documents.0.document.id")
    assert rag_spans[0]["attributes"].get("tag.tags")

    eval_spans = [s for s in spans if s["attributes"].get("openinference.span.kind") == "EVALUATOR"]
    assert eval_spans
    assert eval_spans[0]["attributes"].get("eval.score") is not None
    assert eval_spans[0]["attributes"].get("tag.tags")


@pytest.mark.asyncio
async def test_studio_graph_minimal_input_invocation(monkeypatch: pytest.MonkeyPatch) -> None:
    from langgraph.checkpoint.memory import MemorySaver

    from coordinator.config import settings
    from coordinator.graph import build_travel_graph
    from coordinator.studio import graph as studio_graph

    assert studio_graph is not None
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("USE_LIVE_WEATHER", "false")
    monkeypatch.setenv("USE_LIVE_FX", "false")
    monkeypatch.setenv("USE_LIVE_FLIGHTS", "false")
    monkeypatch.setenv("USE_LIVE_HOTELS", "false")
    monkeypatch.setenv("DUFFEL_API_KEY", "")
    monkeypatch.setenv("LITEAPI_API_KEY", "")
    monkeypatch.setattr(settings, "llm_provider", "mock")

    # Verify intake_node normalizes missing defaults when invoked with only request_text
    mem_graph = build_travel_graph(checkpointer=MemorySaver())
    res = await mem_graph.ainvoke(
        {"request_text": "Plan a 3-day Istanbul trip under $600"},
        config={"configurable": {"thread_id": "studio-test-1"}},
    )
    assert res["run_id"].startswith("studio-")
    assert res["budget_cap_usd"] == 600.0
    assert res["quote"]["total_usd"] <= 600.0


def test_get_otlp_endpoints_parses_and_deduplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    from shared.telemetry import get_otlp_endpoints

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://jaeger:4318/v1/traces, http://phoenix:6006/v1/traces")
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://phoenix:6006/v1/traces")

    endpoints = get_otlp_endpoints()
    assert endpoints == [
        "http://jaeger:4318/v1/traces",
        "http://phoenix:6006/v1/traces",
    ]


@pytest.mark.asyncio
async def test_health_and_inspector_probes_do_not_emit_otel_spans(client: AsyncClient) -> None:
    from services.flight_service.main import app as flight_app
    from shared.telemetry import _SHARED_RECORDER

    before_count = len(_SHARED_RECORDER.get_spans())

    assert (await client.get("/api/health")).status_code == 200
    assert (await client.get("/")).status_code == 200
    async with AsyncClient(transport=ASGITransport(app=flight_app), base_url="http://flight") as fc:
        assert (await fc.get("/health")).status_code == 200
        assert (await fc.get("/inspector")).status_code == 200

    new_spans = _SHARED_RECORDER.get_spans()[before_count:]
    assert new_spans == []
