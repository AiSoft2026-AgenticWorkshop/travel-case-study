"""Beginner-friendly CLI walkthrough of the Istanbul Trip & Disruption Recovery scenarios.

Usage:
  python scripts/demo_cli.py --scenario happy
  python scripts/demo_cli.py --scenario disruption-15
  python scripts/demo_cli.py --scenario disruption-25
  python scripts/demo_cli.py --scenario fault-fallback
  python scripts/demo_cli.py --scenario rollback
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from coordinator.cache_store import cache_store
from coordinator.config import settings
from coordinator.graph import build_travel_graph
from shared.telemetry import get_spans_for_run, setup_telemetry


async def run_scenario(scenario: str) -> None:
    settings.ensure_dirs()
    setup_telemetry("coordinator")
    await cache_store.connect()

    conn = await aiosqlite.connect(":memory:")
    checkpointer = AsyncSqliteSaver(conn)
    await checkpointer.setup()
    graph = build_travel_graph(checkpointer)

    run_id = f"cli-{scenario}"
    cfg = {"configurable": {"thread_id": run_id}, "recursion_limit": 25}
    initial_state = {
        "run_id": run_id,
        "request_text": "Plan a 3-day Istanbul trip under $600 with history and street food.",
        "budget_cap_usd": 600.0,
        "config": {
            "flight_fault_mode": "persistent_503" if scenario == "fault-fallback" else "none",
            "simulate_weather_failure": scenario == "fault-fallback",
            "simulate_hotel_hold_failure": scenario == "rollback",
            "disruption_preset": "over_budget_25" if scenario == "disruption-25" else "affordable_15",
            "use_cache": False,
        },
        "replan_count": 0,
        "activity_tier": "standard",
        "react_trace": [],
        "rag_citations": [],
        "events": [],
        "audit_log": [],
        "llm_usage": [],
    }

    print(f"\n=== Running Scenario: {scenario} ===")
    await graph.ainvoke(initial_state, config=cfg)
    snap = await graph.aget_state(cfg)

    if scenario == "rollback":
        print(f"Status: {snap.values['status']}")
        print("Last Event:", snap.values["events"][-1]["summary"])
        await conn.close()
        await cache_store.close()
        return

    print(f"Initial Quote: ${snap.values['quote']['total_usd']} (Hold {snap.values['quote']['hold_id']})")
    await graph.ainvoke(Command(resume={"action": "approve_quote"}), config=cfg)
    snap = await graph.aget_state(cfg)
    print(f"Confirmed Receipt: {snap.values['receipt']['receipt_code']}")

    if scenario in ("disruption-15", "disruption-25"):
        preset = "over_budget_25" if scenario == "disruption-25" else "affordable_15"
        await graph.ainvoke(Command(resume={"action": "trigger_disruption", "scenario": preset}), config=cfg)
        snap = await graph.aget_state(cfg)
        print(f"After Disruption Quote: ${snap.values['quote']['total_usd']} (within_budget={snap.values['quote']['within_budget']})")
        if scenario == "disruption-25":
            await graph.ainvoke(Command(resume={"action": "raise_budget", "new_budget_usd": 605.0}), config=cfg)
        await graph.ainvoke(Command(resume={"action": "approve_quote"}), config=cfg)
        snap = await graph.aget_state(cfg)
        print(f"Recovery Confirmed Receipt: {snap.values['receipt']['receipt_code']}")

    await graph.ainvoke(Command(resume={"action": "end_scenario"}), config=cfg)
    snap = await graph.aget_state(cfg)
    spans = get_spans_for_run(run_id)
    print(f"Trajectory Evaluation: {snap.values['evaluation']['score']}")
    print(f"ReAct Steps Recorded: {len(snap.values['react_trace'])}")
    print(f"RAG Citations: {[c['doc_id'] for c in snap.values['rag_citations']]}")
    print(f"OpenTelemetry Spans Recorded: {len(spans)}")

    await conn.close()
    await cache_store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--scenario",
        choices=["happy", "disruption-15", "disruption-25", "fault-fallback", "rollback"],
        default="happy",
    )
    args = parser.parse_args()
    asyncio.run(run_scenario(args.scenario))
