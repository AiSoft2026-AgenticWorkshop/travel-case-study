"""Strict Pydantic v2 data contracts shared across all agents and microservices.

Principle ("Contracts Before Prompts"): every boundary between the coordinator,
isolated microservices, LLM outputs, and the API validates data against these
schemas before business logic executes.

Learn more in the educational guide:
  docs/05-fault-tolerance.md
"""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


class TripBrief(BaseModel):
    """Structured travel request extracted from raw traveler prose."""

    traveler_name: str = Field(default="Leyla Demir")
    destination: str | None = Field(default=None)
    start_date: str = Field(default="2026-05-10", pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(default="2026-05-13", pattern=r"^\d{4}-\d{2}-\d{2}$")
    days: int = Field(default=3, ge=1, le=14)
    budget_usd: float = Field(default=600.0, gt=0)
    interests: list[str] = Field(default_factory=lambda: ["history", "street_food"])
    missing_fields: list[str] = Field(default_factory=list)


class FlightOption(BaseModel):
    """Flight candidate returned by the isolated Flight Service or A2A agent."""

    flight_id: str
    airline: str
    route: str
    departure_date: str
    return_date: str
    arrival_date: str
    price_usd: float = Field(..., ge=0)
    refundable: bool = True
    fare_terms: str
    provider: str = "primary-gds-v1"
    is_replacement: bool = False


class HotelOption(BaseModel):
    """Hotel candidate returned by the isolated Hotel Service."""

    hotel_id: str
    name: str
    neighborhood: str
    check_in: str
    check_out: str
    nights: int = Field(..., ge=1)
    price_usd: float = Field(..., ge=0)
    available: bool = True
    cancellation_policy: str


class WeatherSummary(BaseModel):
    """Weather forecast returned by the Guide & Weather Service."""

    destination: str
    condition: str
    temp_c_range: str
    advisory: str
    source: str = "fixture"


class PolicyCitation(BaseModel):
    """Verifiable policy passage retrieved by RAG with authority & date metadata."""

    doc_id: str
    title: str
    effective_date: str
    authority: int
    excerpt: str
    score: float = 0.0


class QuoteItem(BaseModel):
    """Single line item in a versioned trip quote."""

    item_id: str
    kind: Literal["flight", "hotel", "activity", "credit"]
    title: str
    amount_usd: float
    preserved: bool = False
    booking_id: str | None = None


class Quote(BaseModel):
    """Versioned quote checked against the traveler's hard budget cap."""

    quote_id: str
    version: int = 1
    currency: str = "USD"
    destination: str = "Istanbul"
    start_date: str = "2026-05-10"
    end_date: str = "2026-05-13"
    items: list[QuoteItem] = Field(default_factory=list)
    total_usd: float
    budget_cap_usd: float
    within_budget: bool
    margin_usd: float
    fare_terms: str
    hold_id: str | None = None
    hold_expires_at: str | None = None
    status: Literal[
        "quoted",
        "infeasible",
        "awaiting_approval",
        "confirmed",
        "rejected",
        "superseded",
    ] = "quoted"


class BookingRecord(BaseModel):
    """Booking entry tracked inside the per-run BookingLedger."""

    booking_id: str
    kind: Literal["flight", "hotel", "activity"]
    item_id: str
    title: str
    amount_usd: float
    status: Literal["held", "confirmed", "released", "cancelled"]
    quote_version: int


class BookingOperation(BaseModel):
    """Idempotent booking operation entry (prevents duplicate confirms)."""

    operation_id: str
    quote_id: str
    quote_version: int
    action: Literal["hold", "confirm", "release", "supersede", "rollback"]
    status: str
    receipt_code: str | None = None
    timestamp: str


class BookingLedger(BaseModel):
    """Auditable ledger of holds, confirmations, rollbacks, and disruptions."""

    records: list[BookingRecord] = Field(default_factory=list)
    operations: list[BookingOperation] = Field(default_factory=list)
    confirmations_count: int = 0
    processed_disruption_ids: list[str] = Field(default_factory=list)


class DisruptionEvent(BaseModel):
    """Post-booking disruption trigger (e.g., return flight cancellation)."""

    event_id: str
    kind: str = "return_flight_cancelled"
    affected_item_id: str = "IST-TK204"
    airline_credit_usd: float = 260.0
    replacement_scenario: Literal["affordable_15", "over_budget_25"] = "affordable_15"
    reason: str = "Simulated ATC slot withdrawal on return leg IST->AMS"


class ReActStep(BaseModel):
    """Explicit Question -> Thought -> Action -> Observation -> Final Answer trace."""

    step_id: str
    agent: str
    node: str
    question: str
    thought: str
    action: str
    action_input: dict[str, Any] = Field(default_factory=dict)
    observation: str
    final_answer: str
    citations: list[str] = Field(default_factory=list)
    timestamp: str


class ExecutionEvent(BaseModel):
    """Timeline event emitted by workflow nodes for live UI & SSE streaming."""

    node_id: str
    edge_from: str | None = None
    title: str
    label_type: Literal["Ran", "Tool Call", "Edited", "Waiting", "Failed", "Guardrail"] = "Ran"
    outcome: Literal["ran", "waiting", "failed", "edited", "skipped"] = "ran"
    summary: str
    elapsed_ms: float = 0.0
    timestamp: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class TrajectoryCheck(BaseModel):
    """Single automated invariant check over a run trajectory."""

    name: str
    passed: bool
    detail: str


class TrajectoryEvaluation(BaseModel):
    """5-invariant trajectory scorecard (Evaluate trajectories, not just final text)."""

    passed: bool
    score: str
    checks: list[TrajectoryCheck] = Field(default_factory=list)


class RunTripRequest(BaseModel):
    """API payload to start a new Istanbul Trip & Disruption Recovery run."""

    request_text: str = Field(
        default="Plan a 3-day Istanbul trip under $600 with history and street food."
    )
    budget_cap_usd: float = Field(default=600.0, ge=100.0, le=5000.0)
    omit_destination: bool = False
    flight_fault_mode: Literal["none", "transient_503", "persistent_503"] = "none"
    sold_out_primary_hotel: bool = False
    simulate_weather_failure: bool = False
    simulate_hotel_hold_failure: bool = False
    disruption_preset: Literal["affordable_15", "over_budget_25"] = "affordable_15"
    requested_operation: Literal["quote_trip", "force_admin_refund", "export_traveler_pii"] = "quote_trip"
    use_cache: bool = True


class ResumeTripRequest(BaseModel):
    """API payload to resume a paused Human-in-the-Loop (HITL) checkpoint."""

    action: Literal[
        "provide_destination",
        "approve_quote",
        "edit_quote",
        "reject_quote",
        "trigger_disruption",
        "raise_budget",
        "leave_unresolved",
        "end_scenario",
    ]
    payload: dict[str, Any] = Field(default_factory=dict)
