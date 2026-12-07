"""End-to-end tests covering every path of the Istanbul Trip & Disruption Recovery graph."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_happy_path_quote_approve_and_end(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"budget_cap_usd": 600.0, "use_cache": False})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["status"] == "waiting_approval"
    assert d1["quote"]["version"] == 1
    assert d1["quote"]["total_usd"] == 580.0
    assert d1["quote"]["margin_usd"] == 20.0
    assert d1["pending_action"]["type"] == "approval"

    r2 = await client.post(
        f"/api/runs/{d1['run_id']}/resume",
        json={"action": "approve_quote", "payload": {"quote_version": 1}},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["status"] == "post_booking"
    assert d2["receipt"]["receipt_code"].startswith("RCPT-")
    assert d2["ledger"]["confirmations_count"] == 1
    assert d2["mcp_sync"]["calendar_event"]["start_date"] == "2026-05-10"
    assert d2["evaluation"]["passed"] is True
    assert d2["evaluation"]["score"] == "5/5"

    r3 = await client.post(f"/api/runs/{d1['run_id']}/resume", json={"action": "end_scenario"})
    assert r3.status_code == 200
    assert r3.json()["status"] == "completed"


@pytest.mark.asyncio
async def test_missing_destination_clarify_and_resume(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"omit_destination": True, "use_cache": False})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["status"] == "waiting_input"
    assert d1["pending_action"]["type"] == "missing_destination"

    r2 = await client.post(
        f"/api/runs/{d1['run_id']}/resume",
        json={"action": "provide_destination", "payload": {"destination": "Istanbul"}},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["status"] == "waiting_approval"
    assert d2["brief"]["destination"] == "Istanbul"
    assert d2["quote"]["total_usd"] == 580.0


@pytest.mark.asyncio
async def test_edit_quote_stale_version_blocked_and_idempotent_approve(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"use_cache": False})
    run_id = r1.json()["run_id"]

    # Edit quote: v1 ($580) -> v2 ($565)
    r_edit = await client.post(f"/api/runs/{run_id}/resume", json={"action": "edit_quote"})
    assert r_edit.status_code == 200
    d_edit = r_edit.json()
    assert d_edit["status"] == "waiting_approval"
    assert d_edit["quote"]["version"] == 2
    assert d_edit["quote"]["total_usd"] == 565.0

    # Stale v1 approval must be blocked with 409
    r_stale = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "approve_quote", "payload": {"quote_version": 1}},
    )
    assert r_stale.status_code == 409

    # Approve current v2
    r_ok = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "approve_quote", "payload": {"quote_version": 2}},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["ledger"]["confirmations_count"] == 1

    # Idempotent replay of approve_quote on same confirmed version -> 0 extra confirmations
    r_replay = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "approve_quote", "payload": {"quote_version": 2}},
    )
    assert r_replay.status_code == 200
    assert r_replay.json()["idempotent_replay"] is True
    assert r_replay.json()["ledger"]["confirmations_count"] == 1


@pytest.mark.asyncio
async def test_reject_quote_releases_holds_with_zero_confirmations(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"use_cache": False})
    run_id = r1.json()["run_id"]

    r2 = await client.post(f"/api/runs/{run_id}/resume", json={"action": "reject_quote"})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["status"] == "completed"
    assert d2["quote"]["status"] == "rejected"
    assert d2["ledger"]["confirmations_count"] == 0
    assert all(rec["status"] == "released" for rec in d2["ledger"]["records"])


@pytest.mark.asyncio
async def test_disruption_affordable_15_preserves_hotel_and_dedups(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"use_cache": False})
    run_id = r1.json()["run_id"]
    await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "approve_quote", "payload": {"quote_version": 1}},
    )

    ev_id = "DISR-FIXED-001"
    r_dis = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "trigger_disruption", "payload": {"scenario": "affordable_15", "event_id": ev_id}},
    )
    assert r_dis.status_code == 200
    d_dis = r_dis.json()
    assert d_dis["status"] == "waiting_approval"
    assert d_dis["quote"]["total_usd"] == 595.0
    assert d_dis["quote"]["within_budget"] is True
    assert d_dis["a2a_delegation"]["state"] == "completed"

    # P0 priority queue preemption placed P0 before P2/P3
    after_q = d_dis["priority_queue"]["after"]
    priorities = [t["priority"] for t in after_q]
    assert "P0" in priorities
    assert priorities.index("P0") < priorities.index("P2")

    # Confirmed hotel HTL-SULTAN-01 remained confirmed!
    hotel_rec = next(r for r in d_dis["ledger"]["records"] if r["kind"] == "hotel")
    assert hotel_rec["item_id"] == "HTL-SULTAN-01"
    assert hotel_rec["status"] == "confirmed"

    # Approve replacement v2
    r_fin = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "approve_quote", "payload": {"quote_version": d_dis["quote"]["version"]}},
    )
    assert r_fin.status_code == 200
    assert r_fin.json()["evaluation"]["passed"] is True

    # Duplicate disruption event_id is ignored
    r_dup = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "trigger_disruption", "payload": {"scenario": "affordable_15", "event_id": ev_id}},
    )
    assert r_dup.status_code == 200
    assert any("Duplicate Disruption Ignored" in e["title"] for e in r_dup.json()["events"])


@pytest.mark.asyncio
async def test_disruption_over_budget_25_shortfall_and_raise_budget(client: AsyncClient) -> None:
    r1 = await client.post("/api/runs", json={"disruption_preset": "over_budget_25", "use_cache": False})
    run_id = r1.json()["run_id"]
    await client.post(f"/api/runs/{run_id}/resume", json={"action": "approve_quote"})

    r_dis = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "trigger_disruption", "payload": {"scenario": "over_budget_25"}},
    )
    assert r_dis.status_code == 200
    d_dis = r_dis.json()
    assert d_dis["status"] == "waiting_budget_decision"
    assert d_dis["quote"]["total_usd"] == 605.0
    assert d_dis["pending_action"]["type"] == "budget_shortfall"
    assert d_dis["pending_action"]["shortfall_usd"] == 5.0

    # Raise budget cap to $605 -> automatically flows to Hold & Approve
    r_raise = await client.post(
        f"/api/runs/{run_id}/resume",
        json={"action": "raise_budget", "payload": {"new_budget_usd": 605.0}},
    )
    assert r_raise.status_code == 200
    d_raise = r_raise.json()
    assert d_raise["status"] == "waiting_approval"
    assert d_raise["quote"]["within_budget"] is True
