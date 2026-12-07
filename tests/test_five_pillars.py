"""Tests explicitly verifying all 5 Production Engineering Pillars from Chapter 3."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from coordinator.evaluator import evaluate_trajectory
from coordinator.guardrails import scrub_and_verify_output


@pytest.mark.asyncio
async def test_pillar1_observability_otel_spans_and_smart_routing(client: AsyncClient) -> None:
    r = await client.post("/api/runs", json={"use_cache": False})
    assert r.status_code == 200
    data = r.json()
    run_id = data["run_id"]

    # Built-in span recorder captured coordinator + downstream microservice spans
    assert len(data["spans"]) >= 5
    services_seen = {s["service_name"] for s in data["spans"]}
    assert "coordinator" in services_seen
    assert "flight-service" in services_seen
    assert "hotel-service" in services_seen

    # Smart Model Routing used both fast and reasoning tiers
    tiers = {u["tier"] for u in data["llm_usage"]}
    assert tiers == {"fast", "reasoning"}

    trace_res = await client.get(f"/api/runs/{run_id}/trace")
    assert trace_res.status_code == 200
    assert trace_res.json()["span_count"] >= len(data["spans"])


@pytest.mark.asyncio
async def test_pillar2_explainability_react_and_rag_conflict_resolution(client: AsyncClient) -> None:
    r = await client.post("/api/runs", json={"use_cache": False})
    data = r.json()

    # Every specialist produced Question -> Thought -> Action -> Observation -> Final Answer
    assert len(data["react_trace"]) >= 4
    for step in data["react_trace"]:
        assert step["question"]
        assert step["thought"]
        assert step["action"]
        assert step["observation"]
        assert step["final_answer"]

    # RAG resolved POL-BAG-2026 (authority 3) over POL-BAG-2025 (authority 1) & found POL-MUSEUM-2026
    cited_ids = [c["doc_id"] for c in data["rag_citations"]]
    assert "POL-BAG-2026" in cited_ids
    assert "POL-MUSEUM-2026" in cited_ids
    if "POL-BAG-2025" in cited_ids:
        assert cited_ids.index("POL-BAG-2026") < cited_ids.index("POL-BAG-2025")


@pytest.mark.asyncio
async def test_pillar4_scalability_cache_hit_on_second_run(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"use_cache": True})
    assert r1.status_code == 200
    r2 = await client.post("/api/runs", json={"use_cache": True})
    assert r2.status_code == 200
    d2 = r2.json()

    flight_events = [e for e in d2["events"] if e["node_id"] == "search_flights"]
    assert flight_events
    assert flight_events[0]["metadata"].get("cache_hit") is True


@pytest.mark.asyncio
async def test_pillar5_transient_retry_and_persistent_503_fallback(client: AsyncClient) -> None:
    # Transient 503 recovers on retry 2 -> primary flight $260
    r_tr = await client.post("/api/runs", json={"flight_fault_mode": "transient_503", "use_cache": False})
    assert r_tr.status_code == 200
    assert r_tr.json()["selected_flight"]["flight_id"] == "IST-TK204"
    assert r_tr.json()["quote"]["total_usd"] == 580.0

    # Persistent 503 switches to Backup GDS -> IST-TK206-FB ($268 -> $588 total)
    r_fb = await client.post("/api/runs", json={"flight_fault_mode": "persistent_503", "use_cache": False})
    assert r_fb.status_code == 200
    d_fb = r_fb.json()
    assert d_fb["selected_flight"]["flight_id"] == "IST-TK206-FB"
    assert d_fb["quote"]["total_usd"] == 588.0


@pytest.mark.asyncio
async def test_pillar5_weather_fault_containment_and_atomic_rollback(client: AsyncClient) -> None:
    # Weather 503 failure is contained cleanly; quote still succeeds
    r_w = await client.post("/api/runs", json={"simulate_weather_failure": True, "use_cache": False})
    assert r_w.status_code == 200
    d_w = r_w.json()
    assert d_w["weather_degraded"] is True
    assert d_w["status"] == "waiting_approval"
    assert d_w["quote"]["total_usd"] == 580.0

    # Hotel hold failure triggers compensating rollback on flight hold (0 partial holds)
    r_rb = await client.post("/api/runs", json={"simulate_hotel_hold_failure": True, "use_cache": False})
    assert r_rb.status_code == 200
    d_rb = r_rb.json()
    assert d_rb["status"] == "failed_rolled_back"
    assert d_rb["ledger"]["confirmations_count"] == 0
    assert any(op["action"] == "rollback" for op in d_rb["ledger"]["operations"])


@pytest.mark.asyncio
async def test_pillar5_input_guardrail_output_pii_scrubber_and_evaluator(client: AsyncClient) -> None:
    # Input guardrail blocks restricted PII export with zero ledger writes
    r_blk = await client.post("/api/runs", json={"requested_operation": "export_traveler_pii"})
    assert r_blk.status_code == 200
    d_blk = r_blk.json()
    assert d_blk["status"] == "blocked"
    assert d_blk["ledger"] is None

    # Output guardrail scrubs passport, card PAN, and email
    scrub = scrub_and_verify_output(
        "Traveler passport AB1234567 card 4532 1234 5678 9012 email leyla@example.com [POL-BAG-2026]",
        [{"doc_id": "POL-BAG-2026"}],
    )
    assert "[REDACTED_PASSPORT]" in scrub["text"]
    assert "[REDACTED_CARD]" in scrub["text"]
    assert "[REDACTED_EMAIL]" in scrub["text"]
    assert set(scrub["redactions"]) == {"passport_number", "payment_card", "email"}

    # Trajectory Evaluator catches date mismatch & over-budget violations
    bad_eval = evaluate_trajectory(
        {
            "quote": {"total_usd": 650, "budget_cap_usd": 600, "within_budget": False},
            "selected_flight": {"arrival_date": "2026-05-11"},
            "selected_hotel": {"check_in": "2026-05-10"},
            "ledger": {"operations": [], "records": [], "processed_disruption_ids": []},
            "react_trace": [],
            "rag_citations": [],
        }
    )
    assert bad_eval.passed is False
    assert bad_eval.score == "2/5"
