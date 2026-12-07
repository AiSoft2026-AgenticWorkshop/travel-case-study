"""LangGraph Shared State (`TripState`) for the Istanbul Trip & Disruption Recovery Workflow.

Annotated list fields use `operator.add` reducers so concurrent parallel branches
(`search_flights`, `search_hotels`, `search_guide_weather`) safely append their
ReAct steps, RAG citations, events, and LLM usage metrics without overwriting each other.

Learn more in the educational guide:
  docs/06-langgraph-walkthrough.md
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class TripState(TypedDict, total=False):
    run_id: str
    request_text: str
    budget_cap_usd: float
    config: dict[str, Any]

    # Workflow lifecycle status
    status: str  # running | waiting_input | waiting_approval | waiting_budget_decision | post_booking | completed | blocked | failed_rolled_back
    route: str
    destination_override: str | None
    replan_count: int
    activity_tier: str  # standard ($80) | lite ($65)

    # Domain artifacts
    brief: dict[str, Any]
    selected_flight: dict[str, Any]
    selected_hotel: dict[str, Any]
    weather: dict[str, Any] | None
    weather_degraded: bool
    quote: dict[str, Any]
    ledger: dict[str, Any]
    active_holds: dict[str, str]  # {"flight_hold_id": ..., "hotel_hold_id": ...}
    receipt: dict[str, Any] | None
    disruption_event: dict[str, Any] | None
    disruption_duplicate: bool
    a2a_delegation: dict[str, Any] | None
    mcp_sync: dict[str, Any] | None
    priority_queue: dict[str, Any] | None
    output_guardrail: dict[str, Any] | None
    final_dossier: str | None
    evaluation: dict[str, Any] | None

    # Parallel-safe append-only logs & traces
    react_trace: Annotated[list[dict[str, Any]], operator.add]
    rag_citations: Annotated[list[dict[str, Any]], operator.add]
    events: Annotated[list[dict[str, Any]], operator.add]
    audit_log: Annotated[list[dict[str, Any]], operator.add]
    llm_usage: Annotated[list[dict[str, Any]], operator.add]
