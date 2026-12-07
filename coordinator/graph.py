"""LangGraph State Machine implementing the Istanbul Trip & Disruption Recovery Case Study.

Maps 1-to-1 to the case-study architecture diagram:
  Request -> Route -> [Ask Detail] -> Trip Brief -> (Flights || Hotels || Guide/Weather)
  -> Quote & Budget -> [Shortfall Ask] -> Prepare Hold -> Hold & Approve
  -> [Edit Quote | Release Hold | Confirmed] -> Disruption? -> [Replan Flight -> Quote & Budget]

Every node records OpenTelemetry spans, emits ExecutionEvents, and appends structured
ReAct decision trails so learners can inspect the "Why" behind every action.

Learn more in the educational guide:
  docs/06-langgraph-walkthrough.md
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from coordinator.cache_store import cache_store
from coordinator.evaluator import evaluate_trajectory
from coordinator.guardrails import check_input_guardrail, scrub_and_verify_output
from coordinator.llm_router import deterministic_extract_brief_fields, llm_router
from coordinator.resilience import SimpleCircuitBreaker, atomic_place_holds, call_with_retry
from coordinator.service_clients import flight_client, guide_client, hotel_client
from coordinator.state import TripState
from shared.schemas import (
    BookingLedger,
    BookingOperation,
    BookingRecord,
    DisruptionEvent,
    ExecutionEvent,
    FlightOption,
    HotelOption,
    Quote,
    QuoteItem,
    ReActStep,
    TripBrief,
)
from shared.telemetry import get_tracer, tag_span

tracer = get_tracer(__name__, service_name="coordinator")
_FLIGHT_BREAKER = SimpleCircuitBreaker(name="flight-service", failure_threshold=3)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _event(
    node_id: str,
    title: str,
    summary: str,
    *,
    edge_from: str | None = None,
    label_type: Literal["Ran", "Tool Call", "Edited", "Waiting", "Failed", "Guardrail"] = "Ran",
    outcome: Literal["ran", "waiting", "failed", "edited", "skipped"] = "ran",
    t0: float | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    elapsed = round((time.perf_counter() - t0) * 1000.0, 2) if t0 is not None else 0.0
    return ExecutionEvent(
        node_id=node_id,
        edge_from=edge_from,
        title=title,
        label_type=label_type,
        outcome=outcome,
        summary=summary,
        elapsed_ms=elapsed,
        timestamp=_utc_now(),
        metadata=metadata or {},
    ).model_dump()


def _react(
    *,
    agent: str,
    node: str,
    question: str,
    thought: str,
    action: str,
    action_input: dict[str, Any],
    observation: str,
    final_answer: str,
    citations: list[str] | None = None,
) -> dict[str, Any]:
    return ReActStep(
        step_id=f"{node}-{int(time.time() * 1000) % 100000}",
        agent=agent,
        node=node,
        question=question,
        thought=thought,
        action=action,
        action_input=action_input,
        observation=observation,
        final_answer=final_answer,
        citations=citations or [],
        timestamp=_utc_now(),
    ).model_dump()


class _RouteDecision(BaseModel):
    route: Literal["plan", "missing"]
    reason: str


class _CriticAudit(BaseModel):
    date_aligned: bool
    tuesday_museum_fixed: bool
    critic_note: str


class _DossierOutput(BaseModel):
    summary_markdown: str = Field(..., min_length=10)


# ---------------------------------------------------------------------------
# Graph Nodes
# ---------------------------------------------------------------------------
async def intake_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state.get("run_id") or f"studio-{uuid.uuid4().hex[:8]}"
    request_text = state.get("request_text") or "Plan a 3-day Istanbul trip under $600 with history and street food."
    budget_cap_usd = float(state.get("budget_cap_usd") or 600.0)
    cfg = state.get("config") or {}
    with tracer.start_as_current_span("node.intake") as span:
        tag_span(
            span,
            kind="GUARDRAIL",
            tags=["pillar-5:safety", "guardrail", "input-check"],
            session_id=run_id,
            input_value=request_text[:500],
        )
        guard = check_input_guardrail(
            request_text,
            cfg.get("requested_operation", "quote_trip"),
        )
        if not guard["allowed"]:
            span.set_attribute("output.value", f"blocked: {guard['reason']}")
            return {
                "run_id": run_id,
                "request_text": request_text,
                "budget_cap_usd": budget_cap_usd,
                "config": cfg,
                "replan_count": state.get("replan_count", 0),
                "activity_tier": state.get("activity_tier", "standard"),
                "status": "blocked",
                "audit_log": [guard],
                "events": [
                    _event(
                        "intake",
                        "Input Guardrail Blocked Request",
                        guard["reason"],
                        label_type="Guardrail",
                        outcome="failed",
                        t0=t0,
                        metadata=guard,
                    )
                ],
            }

        span.set_attribute("output.value", f"allowed (cap=${budget_cap_usd:.0f})")
        return {
            "run_id": run_id,
            "request_text": request_text,
            "budget_cap_usd": budget_cap_usd,
            "config": cfg,
            "replan_count": state.get("replan_count", 0),
            "activity_tier": state.get("activity_tier", "standard"),
            "status": "running",
            "audit_log": [guard],
            "events": [
                _event(
                    "intake",
                    "Traveler Request Received",
                    f"Authorized request (cap=${budget_cap_usd:.0f})",
                    t0=t0,
                )
            ],
        }


def route_after_intake(state: TripState) -> str:
    return END if state.get("status") == "blocked" else "route"


async def route_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state["run_id"]
    cfg = state.get("config", {})
    omit_dest = bool(cfg.get("omit_destination", False))
    req_text = state.get("request_text", "")

    with tracer.start_as_current_span("node.route") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "routing", "pillar-4:fast-tier"],
            session_id=run_id,
            input_value=req_text[:500],
        )
        has_dest = (not omit_dest) and any(
            c in req_text.lower() for c in ("istanbul", "lisbon", "cappadocia", "antalya")
        )
        decision, usage = await llm_router.complete_structured(
            run_id=run_id,
            tier="fast",
            system_prompt="Classify whether the trip request contains a destination ('plan') or is missing one ('missing').",
            user_prompt=req_text,
            response_model=_RouteDecision,
            mock_factory=lambda: {
                "route": "plan" if has_dest else "missing",
                "reason": "Destination present in request" if has_dest else "Destination missing; ask traveler",
            },
        )
        chosen = "missing" if omit_dest else decision.route
        span.set_attribute("route.decision", chosen)
        return {
            "route": chosen,
            "llm_usage": [usage],
            "react_trace": [
                _react(
                    agent="Trip Supervisor",
                    node="route",
                    question=req_text,
                    thought=f"Using Fast tier ({usage['model']}) to validate destination completeness.",
                    action="classify_route",
                    action_input={"omit_destination": omit_dest},
                    observation=f"route={chosen} ({decision.reason})",
                    final_answer=f"Routing to {'ask_detail' if chosen == 'missing' else 'trip_brief'}.",
                )
            ],
            "events": [
                _event(
                    "route",
                    f"Route Request -> {chosen}",
                    decision.reason,
                    edge_from="intake",
                    t0=t0,
                )
            ],
        }


def route_after_classify(state: TripState) -> str:
    return "ask_detail" if state.get("route") == "missing" else "trip_brief"


async def ask_detail_node(state: TripState) -> Command[Literal["trip_brief"]]:
    """Pure HITL interrupt node asking traveler for missing destination."""
    answer = interrupt(
        {
            "type": "missing_destination",
            "prompt": "Where would you like to travel? (Try: Istanbul)",
            "default_value": "Istanbul",
        }
    )
    dest = str((answer or {}).get("destination", "Istanbul")).strip() or "Istanbul"
    return Command(
        goto="trip_brief",
        update={
            "destination_override": dest,
            "status": "running",
            "events": [
                _event(
                    "ask_detail",
                    "Destination Supplied -> Resume",
                    f"Traveler provided destination={dest}",
                    edge_from="route",
                    label_type="Edited",
                    outcome="edited",
                )
            ],
        },
    )


async def trip_brief_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state["run_id"]
    cfg = state.get("config", {})
    req_text = state.get("request_text", "")
    dest_override = state.get("destination_override")
    effective_text = f"{req_text} in {dest_override}" if dest_override else req_text

    with tracer.start_as_current_span("node.trip_brief") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "extraction", "pillar-4:fast-tier"],
            session_id=run_id,
            input_value=effective_text[:500],
        )
        brief_obj, usage = await llm_router.complete_structured(
            run_id=run_id,
            tier="fast",
            system_prompt="Extract a strict TripBrief JSON contract from the traveler request.",
            user_prompt=effective_text,
            response_model=TripBrief,
            mock_factory=lambda: deterministic_extract_brief_fields(
                effective_text,
                float(state.get("budget_cap_usd", 600.0)),
                omit_dest=False,
            ),
        )
        if dest_override:
            brief_obj.destination = dest_override
            brief_obj.missing_fields = []
        if not brief_obj.destination:
            brief_obj.destination = "Istanbul"

        span.set_attribute("brief.destination", brief_obj.destination)
        return {
            "brief": brief_obj.model_dump(),
            "llm_usage": [usage],
            "events": [
                _event(
                    "trip_brief",
                    "Extract & Validate Trip Brief",
                    f"Validated {brief_obj.days}d {brief_obj.destination} brief (cap=${brief_obj.budget_usd:.0f})",
                    edge_from="ask_detail" if dest_override else "route",
                    t0=t0,
                )
            ],
        }


async def search_flights_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state["run_id"]
    cfg = state.get("config", {})
    brief = state["brief"]
    dest = brief["destination"]
    dep_date = brief["start_date"]
    fault_mode = cfg.get("flight_fault_mode", "none")
    use_cache = bool(cfg.get("use_cache", True))
    cache_key = f"cache:flight:{dest}:{dep_date}:{fault_mode}"

    with tracer.start_as_current_span("node.search_flights") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "parallel-fanout", "flights"],
            session_id=run_id,
            input_value=f"dest={dest}, date={dep_date}, fault_mode={fault_mode}",
        )

        if use_cache and fault_mode == "none":
            cached = await cache_store.get_json(cache_key)
            if cached:
                span.set_attribute("cache.hit", True)
                chosen = cached[0]
                return {
                    "selected_flight": chosen,
                    "react_trace": [
                        _react(
                            agent="Flight Specialist",
                            node="search_flights",
                            question=f"Find return flight to {dest} on {dep_date}",
                            thought="Check Redis cache first to reduce GDS latency and API load.",
                            action="cache.get",
                            action_input={"key": cache_key},
                            observation=f"Cache HIT: {chosen['flight_id']} (${chosen['price_usd']:.0f})",
                            final_answer=f"Selected cached {chosen['flight_id']} (${chosen['price_usd']:.0f}).",
                        )
                    ],
                    "events": [
                        _event(
                            "search_flights",
                            "Flights (Redis Cache HIT)",
                            f"Cache hit: {chosen['flight_id']} (${chosen['price_usd']:.0f})",
                            edge_from="trip_brief",
                            label_type="Tool Call",
                            t0=t0,
                            metadata={"cache_hit": True},
                        )
                    ],
                }

        span.set_attribute("cache.hit", False)
        attempts = 1
        try:
            res, attempts = await call_with_retry(
                "flight_search",
                lambda att: flight_client.search(
                    run_id=run_id,
                    destination=dest,
                    departure_date=dep_date,
                    fault_mode=fault_mode,
                    attempt=att,
                ),
                run_id=run_id,
            )
            _FLIGHT_BREAKER.record_success()
            chosen = res["options"][0]
            if use_cache and fault_mode == "none":
                await cache_store.set_json(cache_key, res["options"], ttl_s=120)

            summary = f"{chosen['flight_id']} (${chosen['price_usd']:.0f})"
            if attempts > 1:
                summary = f"Recovered from 503 on retry {attempts}; selected {summary}"

            return {
                "selected_flight": chosen,
                "react_trace": [
                    _react(
                        agent="Flight Specialist",
                        node="search_flights",
                        question=f"Find return flight to {dest} on {dep_date}",
                        thought=f"Call isolated flight-service with bounded retry (fault_mode={fault_mode}).",
                        action="flight_service.search",
                        action_input={"destination": dest, "departure_date": dep_date, "attempts": attempts},
                        observation=summary,
                        final_answer=f"Returning {chosen['flight_id']} at ${chosen['price_usd']:.0f}.",
                    )
                ],
                "events": [
                    _event(
                        "search_flights",
                        "Flights" + (" (Retry Recovered)" if attempts > 1 else ""),
                        summary,
                        edge_from="trip_brief",
                        label_type="Edited" if attempts > 1 else "Tool Call",
                        outcome="edited" if attempts > 1 else "ran",
                        t0=t0,
                        metadata={"attempts": attempts, "cache_hit": False},
                    )
                ],
            }
        except Exception:
            _FLIGHT_BREAKER.record_failure()
            fallback = FlightOption(
                flight_id="IST-TK206-FB",
                airline="Anatolia Sky Backup GDS",
                route="AMS -> IST -> AMS",
                departure_date=dep_date,
                return_date=brief["end_date"],
                arrival_date=dep_date,
                price_usd=268.0,
                refundable=True,
                fare_terms="Fallback GDS Flex (+$8 vs primary), 1 carry-on + 20kg bag",
                provider="backup-gds-v2",
            ).model_dump()
            span.set_attribute("resilience.fallback_provider", "backup-gds-v2")
            return {
                "selected_flight": fallback,
                "react_trace": [
                    _react(
                        agent="Flight Specialist",
                        node="search_flights",
                        question=f"Find return flight to {dest} on {dep_date}",
                        thought="Primary GDS failed persistently with 503 after retries; switch to Backup GDS.",
                        action="backup_gds.search",
                        action_input={"provider": "backup-gds-v2"},
                        observation="Backup GDS returned IST-TK206-FB ($268)",
                        final_answer="Fault contained via Backup GDS fallback IST-TK206-FB ($268).",
                    )
                ],
                "events": [
                    _event(
                        "search_flights",
                        "Flights (Backup GDS Fallback)",
                        "Primary 503 persisted; switched to IST-TK206-FB ($268)",
                        edge_from="trip_brief",
                        label_type="Edited",
                        outcome="edited",
                        t0=t0,
                        metadata={"fallback": True},
                    )
                ],
            }


async def search_hotels_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state["run_id"]
    cfg = state.get("config", {})
    brief = state["brief"]
    dest = brief["destination"]
    sold_out = bool(cfg.get("sold_out_primary_hotel", False))
    use_cache = bool(cfg.get("use_cache", True))
    cache_key = f"cache:hotel:{dest}:{brief['start_date']}:{sold_out}"

    with tracer.start_as_current_span("node.search_hotels") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "parallel-fanout", "hotels"],
            session_id=run_id,
            input_value=f"dest={dest}, sold_out={sold_out}",
        )
        options: list[dict[str, Any]] | None = None
        cache_hit = False

        if use_cache and not sold_out:
            options = await cache_store.get_json(cache_key)
            cache_hit = options is not None

        if options is None:
            res = await hotel_client.search(
                run_id=run_id,
                destination=dest,
                check_in=brief["start_date"],
                check_out=brief["end_date"],
                sold_out_primary=sold_out,
            )
            options = res["options"]
            if use_cache and not sold_out:
                await cache_store.set_json(cache_key, options, ttl_s=120)

        span.set_attribute("cache.hit", cache_hit)
        available = [h for h in options if h.get("available", True)]
        chosen = available[0]
        return {
            "selected_hotel": chosen,
            "react_trace": [
                _react(
                    agent="Hotel Specialist",
                    node="search_hotels",
                    question=f"Find available hotel in {dest} for {brief['start_date']}..{brief['end_date']}",
                    thought="Query isolated hotel-service and pick top available hotel matching arrival date.",
                    action="hotel_service.search",
                    action_input={"sold_out_primary": sold_out, "cache_hit": cache_hit},
                    observation=f"Selected {chosen['hotel_id']} (${chosen['price_usd']:.0f})",
                    final_answer=f"Matched {chosen['name']} (${chosen['price_usd']:.0f}).",
                    citations=["POL-HOTEL-2026"],
                )
            ],
            "events": [
                _event(
                    "search_hotels",
                    "Hotels" + (" (Fallback)" if sold_out else ""),
                    f"Selected {chosen['hotel_id']} (${chosen['price_usd']:.0f})",
                    edge_from="trip_brief",
                    label_type="Edited" if sold_out else "Tool Call",
                    outcome="edited" if sold_out else "ran",
                    t0=t0,
                    metadata={"cache_hit": cache_hit},
                )
            ],
        }


async def search_guide_weather_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state["run_id"]
    cfg = state.get("config", {})
    brief = state["brief"]
    sim_weather_fail = bool(cfg.get("simulate_weather_failure", False))

    with tracer.start_as_current_span("node.search_guide_weather") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "parallel-fanout", "guide-weather"],
            session_id=run_id,
            input_value=f"dest={brief['destination']}, sim_weather_fail={sim_weather_fail}",
        )
        weather: dict[str, Any] | None = None
        weather_degraded = False
        try:
            weather = await guide_client.get_weather(
                run_id=run_id,
                destination=brief["destination"],
                simulate_failure=sim_weather_fail,
            )
        except Exception as exc:
            # Fault Containment Barrier (Fig 3.7): optional weather outage never crashes the trip
            weather_degraded = True
            span.set_attribute("fault_containment.weather_degraded", True)
            span.set_attribute("fault_containment.reason", str(exc)[:100])

        rag_bag = await guide_client.rag_search(
            run_id=run_id,
            query="Anatolia Sky carry-on baggage 2026 cancellation credit",
            top_k=2,
        )
        rag_museum = await guide_client.rag_search(
            run_id=run_id,
            query="Topkapi Palace Tuesday museum closed Basilica Cistern",
            top_k=2,
        )
        seen_ids: set[str] = set()
        citations: list[dict[str, Any]] = []
        for c in rag_bag.get("citations", []) + rag_museum.get("citations", []):
            if c["doc_id"] not in seen_ids:
                seen_ids.add(c["doc_id"])
                citations.append(c)

        cited_ids = [c["doc_id"] for c in citations]
        obs = (
            f"Weather degraded cleanly (Fault Containment); RAG returned {cited_ids}"
            if weather_degraded
            else f"Weather={weather['temp_c_range']} ({weather['source']}); RAG returned {cited_ids}"
        )
        return {
            "weather": weather,
            "weather_degraded": weather_degraded,
            "rag_citations": citations,
            "react_trace": [
                _react(
                    agent="Guide & Policy RAG",
                    node="search_guide_weather",
                    question="Verify weather advisory, 2026 baggage bulletin, and museum closures.",
                    thought="Query weather (inside Fault Containment Barrier) and local RAG policy corpus.",
                    action="guide_service.rag_and_weather",
                    action_input={"simulate_weather_failure": sim_weather_fail},
                    observation=obs,
                    final_answer=f"Grounded policy citations attached: {', '.join(cited_ids)}.",
                    citations=cited_ids,
                )
            ],
            "events": [
                _event(
                    "search_guide_weather",
                    "Guide & Weather" + (" (Fault Contained)" if weather_degraded else ""),
                    obs,
                    edge_from="trip_brief",
                    label_type="Guardrail" if weather_degraded else "Tool Call",
                    outcome="edited" if weather_degraded else "ran",
                    t0=t0,
                    metadata={"weather_degraded": weather_degraded, "citations": cited_ids},
                )
            ],
        }


async def quote_and_budget_node(state: TripState) -> dict[str, Any]:
    """Budget & Logic Critic node: aligns dates/museums, builds versioned Quote, checks hard cap."""
    t0 = time.perf_counter()
    run_id = state["run_id"]
    flight = FlightOption.model_validate(state["selected_flight"])
    hotel = HotelOption.model_validate(state["selected_hotel"])
    cap = float(state.get("budget_cap_usd", 600.0))
    activity_tier = state.get("activity_tier", "standard")
    prev_quote = state.get("quote") or {}
    version = int(prev_quote.get("version", 0)) + 1
    disruption = state.get("disruption_event")

    with tracer.start_as_current_span("node.quote_and_budget") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "critic-audit", "pillar-4:reasoning-tier"],
            session_id=run_id,
            input_value=f"flight={flight.flight_id}, hotel={hotel.hotel_id}, cap=${cap:.0f}",
        )
        span.set_attribute("quote.version", version)

        # Reasoning tier Critic audit
        aligned = flight.arrival_date == hotel.check_in
        audit, usage = await llm_router.complete_structured(
            run_id=run_id,
            tier="reasoning",
            system_prompt="Audit date alignment, Tuesday Topkapi closure, and budget constraints.",
            user_prompt=(
                f"Flight {flight.flight_id} arrival={flight.arrival_date} ${flight.price_usd}; "
                f"Hotel {hotel.hotel_id} check_in={hotel.check_in} ${hotel.price_usd}; cap=${cap}"
            ),
            response_model=_CriticAudit,
            mock_factory=lambda: {
                "date_aligned": aligned,
                "tuesday_museum_fixed": True,
                "critic_note": (
                    "Verified arrival==check_in (2026-05-10) and swapped Tuesday Topkapi Palace "
                    "to Basilica Cistern per [POL-MUSEUM-2026]."
                ),
            },
        )

        act_price = 65.0 if activity_tier == "lite" else 80.0
        act_id = "ACT-MUSEUM-LITE" if activity_tier == "lite" else "ACT-HIST-FOOD"
        act_title = (
            "Basilica Cistern & Spice Bazaar Lite Pass (Tuesday-safe)"
            if activity_tier == "lite"
            else "Old City Walk (Basilica Cistern Tue) & Kadikoy Street Food"
        )

        items = [
            QuoteItem(
                item_id=flight.flight_id,
                kind="flight",
                title=f"{flight.airline} ({flight.route})",
                amount_usd=flight.price_usd,
            ),
            QuoteItem(
                item_id=hotel.hotel_id,
                kind="hotel",
                title=f"{hotel.name} ({hotel.nights} nights)",
                amount_usd=hotel.price_usd,
                preserved=bool(disruption),
            ),
            QuoteItem(
                item_id=act_id,
                kind="activity",
                title=act_title,
                amount_usd=act_price,
            ),
        ]

        if disruption:
            credit = float(disruption.get("airline_credit_usd", 260.0))
            items.append(
                QuoteItem(
                    item_id="ORIG-FLT-PAID",
                    kind="flight",
                    title="Original flight spend (IST-TK204, cancelled)",
                    amount_usd=credit,
                )
            )
            items.append(
                QuoteItem(
                    item_id="CREDIT-ORIG-FLT",
                    kind="credit",
                    title="Airline disruption fare credit [POL-CANCEL-2026]",
                    amount_usd=-credit,
                )
            )

        total = round(sum(i.amount_usd for i in items), 2)
        within = total <= cap
        margin = round(cap - total, 2)

        quote = Quote(
            quote_id=f"QT-{run_id[-6:].upper()}-V{version}",
            version=version,
            destination=state["brief"]["destination"],
            start_date=state["brief"]["start_date"],
            end_date=state["brief"]["end_date"],
            items=items,
            total_usd=total,
            budget_cap_usd=cap,
            within_budget=within,
            margin_usd=margin,
            fare_terms=f"{flight.fare_terms}; {hotel.cancellation_policy}",
            status="quoted" if within else "infeasible",
        )
        span.set_attribute("quote.total_usd", total)
        span.set_attribute("quote.within_budget", within)

        summary = (
            f"Quote v{version} = ${total:.0f} <= cap ${cap:.0f} (margin +${margin:.0f})"
            if within
            else f"Quote v{version} = ${total:.0f} EXCEEDS cap ${cap:.0f} (shortfall ${abs(margin):.0f})"
        )
        return {
            "quote": quote.model_dump(),
            "llm_usage": [usage],
            "react_trace": [
                _react(
                    agent="Budget & Logic Critic",
                    node="quote_and_budget",
                    question=f"Does Quote v{version} satisfy date alignment, museum schedule, and ${cap:.0f} cap?",
                    thought=f"Reasoning tier ({usage['model']}) auditing arithmetic and [POL-MUSEUM-2026].",
                    action="audit_quote_and_budget",
                    action_input={"total_usd": total, "cap_usd": cap, "aligned": audit.date_aligned},
                    observation=f"{summary}. {audit.critic_note}",
                    final_answer="PASS -> proceed to hold." if within else "FAIL -> ask traveler for budget increase.",
                    citations=["POL-MUSEUM-2026", "POL-BAG-2026"],
                )
            ],
            "events": [
                _event(
                    "quote_and_budget",
                    "Quote & Budget",
                    summary,
                    edge_from="replan_flight" if disruption else "search_flights",
                    outcome="ran" if within else "failed",
                    t0=t0,
                    metadata={"total_usd": total, "within_budget": within},
                )
            ],
        }


def route_after_budget(state: TripState) -> str:
    return "prepare_hold" if state["quote"]["within_budget"] else "shortfall_ask"


async def shortfall_ask_node(state: TripState) -> Command[Literal["quote_and_budget", "__end__"]]:
    """Pure HITL interrupt when total exceeds the hard budget cap."""
    quote = state["quote"]
    decision = interrupt(
        {
            "type": "budget_shortfall",
            "total_usd": quote["total_usd"],
            "budget_cap_usd": quote["budget_cap_usd"],
            "shortfall_usd": abs(quote["margin_usd"]),
            "suggested_cap_usd": quote["total_usd"],
        }
    )
    action = (decision or {}).get("action", "raise_budget")
    if action == "leave_unresolved":
        return Command(
            goto=END,
            update={
                "status": "completed",
                "events": [
                    _event(
                        "shortfall_ask",
                        "Left Replacement Unresolved",
                        "Budget cap unchanged; preserved unaffected hotel booking.",
                        edge_from="quote_and_budget",
                    )
                ],
            },
        )

    new_cap = float((decision or {}).get("new_budget_usd", quote["total_usd"]))
    return Command(
        goto="quote_and_budget",
        update={
            "budget_cap_usd": new_cap,
            "status": "running",
            "events": [
                _event(
                    "shortfall_ask",
                    "Traveler Raised Hard Budget Cap",
                    f"Updated budget cap to ${new_cap:.0f}; recalculating quote",
                    edge_from="quote_and_budget",
                    label_type="Edited",
                    outcome="edited",
                )
            ],
        },
    )


async def prepare_hold_node(state: TripState) -> dict[str, Any]:
    """Atomic pre-HITL node: places flight & hotel holds with compensating rollback on failure."""
    t0 = time.perf_counter()
    run_id = state["run_id"]
    cfg = state.get("config", {})
    quote = Quote.model_validate(state["quote"])
    ledger = BookingLedger.model_validate(state.get("ledger") or {})
    flight = state["selected_flight"]
    hotel = state["selected_hotel"]
    sim_hold_fail = bool(cfg.get("simulate_hotel_hold_failure", False))

    with tracer.start_as_current_span("node.prepare_hold") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "pillar-5:atomic-hold"],
            session_id=run_id,
            input_value=f"flight={flight['flight_id']}, hotel={hotel['hotel_id']}, v={quote.version}",
        )
        try:
            holds = await atomic_place_holds(
                run_id=run_id,
                quote_version=quote.version,
                flight_id=flight["flight_id"],
                hotel_id=hotel["hotel_id"],
                flight_client=flight_client,
                hotel_client=hotel_client,
                simulate_hotel_hold_failure=sim_hold_fail,
            )
        except Exception as exc:
            ledger.operations.append(
                BookingOperation(
                    operation_id=f"ROLLBACK-{run_id}-V{quote.version}",
                    quote_id=quote.quote_id,
                    quote_version=quote.version,
                    action="rollback",
                    status="rolled_back",
                    timestamp=_utc_now(),
                )
            )
            return {
                "status": "failed_rolled_back",
                "ledger": ledger.model_dump(),
                "active_holds": {},
                "events": [
                    _event(
                        "hold_and_approve",
                        "Atomic Rollback Executed (Zero Partial Holds)",
                        str(exc),
                        edge_from="quote_and_budget",
                        label_type="Guardrail",
                        outcome="failed",
                        t0=t0,
                    )
                ],
            }

        hold_id = f"HOLD-V{quote.version}-{run_id[-4:].upper()}"
        expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
        quote.hold_id = hold_id
        quote.hold_expires_at = expires
        quote.status = "awaiting_approval"

        confirmed_ids = {r.item_id for r in ledger.records if r.status == "confirmed"}
        new_records = [r for r in ledger.records if r.status == "confirmed"]
        for item in quote.items:
            if item.kind in ("flight", "hotel", "activity") and item.item_id not in confirmed_ids and item.item_id != "ORIG-FLT-PAID":
                new_records.append(
                    BookingRecord(
                        booking_id=f"BK-{item.item_id[:8]}-V{quote.version}",
                        kind=item.kind,
                        item_id=item.item_id,
                        title=item.title,
                        amount_usd=item.amount_usd,
                        status="held",
                        quote_version=quote.version,
                    )
                )
        ledger.records = new_records
        ledger.operations.append(
            BookingOperation(
                operation_id=f"HOLD-{quote.quote_id}",
                quote_id=quote.quote_id,
                quote_version=quote.version,
                action="hold",
                status="held",
                timestamp=_utc_now(),
            )
        )

        return {
            "status": "waiting_approval",
            "quote": quote.model_dump(),
            "ledger": ledger.model_dump(),
            "active_holds": {
                "flight_hold_id": holds["flight_hold"]["hold_id"],
                "hotel_hold_id": holds["hotel_hold"]["hold_id"],
            },
            "events": [
                _event(
                    "hold_and_approve",
                    "Placed Atomic Hold -> Awaiting Approval",
                    f"Hold {hold_id} active for Quote v{quote.version} (${quote.total_usd:.0f})",
                    edge_from="quote_and_budget",
                    label_type="Waiting",
                    outcome="waiting",
                    t0=t0,
                )
            ],
        }


def route_after_prepare_hold(state: TripState) -> str:
    return END if state.get("status") == "failed_rolled_back" else "hold_and_approve"


async def hold_and_approve_node(
    state: TripState,
) -> Command[Literal["confirm_booking", "edit_quote", "release_hold"]]:
    """Pure HITL interrupt node gating booking confirmation."""
    quote = state["quote"]
    decision = interrupt(
        {
            "type": "approval",
            "quote_id": quote["quote_id"],
            "quote_version": quote["version"],
            "total_usd": quote["total_usd"],
            "hold_id": quote["hold_id"],
            "hold_expires_at": quote["hold_expires_at"],
        }
    )
    action = (decision or {}).get("action", "approve_quote")
    if action == "edit_quote":
        return Command(goto="edit_quote")
    if action == "reject_quote":
        return Command(goto="release_hold")
    return Command(goto="confirm_booking")


async def edit_quote_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state["run_id"]
    quote = Quote.model_validate(state["quote"])
    ledger = BookingLedger.model_validate(state["ledger"])
    holds = state.get("active_holds", {})

    if holds.get("flight_hold_id"):
        await flight_client.release(
            run_id=run_id, hold_id=holds["flight_hold_id"], operation_id=f"SUP-FLT-{run_id}-V{quote.version}"
        )
    if holds.get("hotel_hold_id"):
        await hotel_client.release(
            run_id=run_id, hold_id=holds["hotel_hold_id"], operation_id=f"SUP-HTL-{run_id}-V{quote.version}"
        )

    for rec in ledger.records:
        if rec.status == "held":
            rec.status = "released"
    ledger.operations.append(
        BookingOperation(
            operation_id=f"SUP-{quote.quote_id}",
            quote_id=quote.quote_id,
            quote_version=quote.version,
            action="supersede",
            status="released",
            timestamp=_utc_now(),
        )
    )

    new_version = quote.version + 1
    new_items: list[QuoteItem] = []
    for item in quote.items:
        if item.kind == "activity":
            new_items.append(
                QuoteItem(
                    item_id="ACT-MUSEUM-LITE",
                    kind="activity",
                    title="Basilica Cistern & Spice Bazaar Lite Pass (Tuesday-safe)",
                    amount_usd=65.0,
                )
            )
        else:
            new_items.append(item)
    new_total = round(sum(i.amount_usd for i in new_items), 2)
    new_quote = Quote(
        quote_id=f"QT-{run_id[-6:].upper()}-V{new_version}",
        version=new_version,
        destination=quote.destination,
        start_date=quote.start_date,
        end_date=quote.end_date,
        items=new_items,
        total_usd=new_total,
        budget_cap_usd=quote.budget_cap_usd,
        within_budget=new_total <= quote.budget_cap_usd,
        margin_usd=round(quote.budget_cap_usd - new_total, 2),
        fare_terms=quote.fare_terms,
        status="quoted",
    )

    return {
        "activity_tier": "lite",
        "quote": new_quote.model_dump(),
        "ledger": ledger.model_dump(),
        "events": [
            _event(
                "edit_quote",
                f"Edit Quote v{quote.version} -> v{new_version}",
                f"Superseded old hold; switched to Lite activity pass (-$15 -> ${new_total:.0f})",
                edge_from="hold_and_approve",
                label_type="Edited",
                outcome="edited",
                t0=t0,
            )
        ],
    }


async def release_hold_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state["run_id"]
    quote = Quote.model_validate(state["quote"])
    ledger = BookingLedger.model_validate(state["ledger"])
    holds = state.get("active_holds", {})

    if holds.get("flight_hold_id"):
        await flight_client.release(
            run_id=run_id, hold_id=holds["flight_hold_id"], operation_id=f"REJ-FLT-{run_id}-V{quote.version}"
        )
    if holds.get("hotel_hold_id"):
        await hotel_client.release(
            run_id=run_id, hold_id=holds["hotel_hold_id"], operation_id=f"REJ-HTL-{run_id}-V{quote.version}"
        )

    for rec in ledger.records:
        if rec.status == "held":
            rec.status = "released"
    ledger.operations.append(
        BookingOperation(
            operation_id=f"REJ-{quote.quote_id}",
            quote_id=quote.quote_id,
            quote_version=quote.version,
            action="release",
            status="released",
            timestamp=_utc_now(),
        )
    )
    quote.status = "rejected"
    return {
        "status": "completed",
        "quote": quote.model_dump(),
        "ledger": ledger.model_dump(),
        "events": [
            _event(
                "release_hold",
                "Release Hold on Rejection",
                "Released all simulated holds; 0 confirmations created",
                edge_from="hold_and_approve",
                label_type="Tool Call",
                t0=t0,
            )
        ],
    }


async def confirm_booking_node(state: TripState) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = state["run_id"]
    quote = Quote.model_validate(state["quote"])
    ledger = BookingLedger.model_validate(state["ledger"])
    holds = state.get("active_holds", {})

    with tracer.start_as_current_span("node.confirm_booking") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "confirm", "mcp-sync"],
            session_id=run_id,
            input_value=f"quote={quote.quote_id} v{quote.version}",
        )
        op_id = f"CONFIRM-{quote.quote_id}-V{quote.version}"

        if holds.get("flight_hold_id"):
            await flight_client.confirm(run_id=run_id, hold_id=holds["flight_hold_id"], operation_id=op_id)
        if holds.get("hotel_hold_id"):
            await hotel_client.confirm(run_id=run_id, hold_id=holds["hotel_hold_id"], operation_id=op_id)

        for rec in ledger.records:
            if rec.status == "held":
                rec.status = "confirmed"
                rec.quote_version = quote.version

        receipt_code = f"RCPT-{run_id[-6:].upper()}-V{quote.version}"
        ledger.operations.append(
            BookingOperation(
                operation_id=op_id,
                quote_id=quote.quote_id,
                quote_version=quote.version,
                action="confirm",
                status="applied",
                receipt_code=receipt_code,
                timestamp=_utc_now(),
            )
        )
        ledger.confirmations_count += 1
        quote.status = "confirmed"

        # MCP Workspace Sync (discover capabilities then invoke calendar.create_event)
        mcp_tools = await guide_client.mcp_call(run_id=run_id, method="tools/list")
        mcp_cal = await guide_client.mcp_call(
            run_id=run_id,
            method="tools/call",
            params={
                "name": "calendar.create_event",
                "arguments": {
                    "run_id": run_id,
                    "title": f"{quote.destination} 3-Day Trip ({receipt_code})",
                    "start_date": quote.start_date,
                    "end_date": quote.end_date,
                    "receipt_code": receipt_code,
                },
            },
        )

        # Final Output Synthesis (Reasoning tier) + Output PII Guardrail
        dossier_obj, usage = await llm_router.complete_structured(
            run_id=run_id,
            tier="reasoning",
            system_prompt="Produce a concise, verified Markdown traveler dossier citing policy IDs.",
            user_prompt=f"Receipt={receipt_code}, Total=${quote.total_usd:.0f}, Flight={state['selected_flight']['flight_id']}, Hotel={state['selected_hotel']['hotel_id']}",
            response_model=_DossierOutput,
            mock_factory=lambda: {
                "summary_markdown": (
                    f"### Confirmed Istanbul Itinerary ({receipt_code})\n"
                    f"- **Flight:** {state['selected_flight']['flight_id']} (${state['selected_flight']['price_usd']:.0f}) [POL-BAG-2026]\n"
                    f"- **Hotel:** {state['selected_hotel']['name']} (${state['selected_hotel']['price_usd']:.0f}) [POL-HOTEL-2026]\n"
                    f"- **Tuesday Schedule:** Basilica Cistern & Spice Bazaar (Topkapi closed Tue) [POL-MUSEUM-2026]\n"
                    f"- **Total:** ${quote.total_usd:.0f} / ${quote.budget_cap_usd:.0f} cap"
                )
            },
        )
        guard_out = scrub_and_verify_output(dossier_obj.summary_markdown, state.get("rag_citations", []))

        receipt = {
            "receipt_code": receipt_code,
            "quote_id": quote.quote_id,
            "quote_version": quote.version,
            "total_usd": quote.total_usd,
            "destination": quote.destination,
            "dates": f"{quote.start_date} to {quote.end_date}",
            "issued_at": _utc_now(),
        }

        updated_snapshot = {
            **state,
            "quote": quote.model_dump(),
            "ledger": ledger.model_dump(),
            "output_guardrail": guard_out,
        }
        with tracer.start_as_current_span("trajectory.evaluate") as eval_span:
            evaluation = evaluate_trajectory(updated_snapshot).model_dump()
            tag_span(
                eval_span,
                kind="EVALUATOR",
                tags=[
                    "pillar-1:eval",
                    "trajectory-eval",
                    "passed" if evaluation.get("passed") else "failed",
                ],
                session_id=run_id,
                input_value={
                    "quote_id": quote.quote_id,
                    "version": quote.version,
                    "confirmations": ledger.confirmations_count,
                },
                output_value=evaluation,
            )
            eval_span.set_attribute("eval.score", evaluation["score"])
            eval_span.set_attribute("eval.passed", evaluation["passed"])
        span.set_attribute("eval.score", evaluation["score"])
        span.set_attribute("eval.passed", evaluation["passed"])
        span.set_attribute(
            "output.value",
            f"receipt={receipt_code}, total=${quote.total_usd:.0f}, eval={evaluation['score']}",
        )

        return {
            "status": "post_booking",
            "quote": quote.model_dump(),
            "ledger": ledger.model_dump(),
            "receipt": receipt,
            "mcp_sync": {
                "tools": mcp_tools.get("result", {}).get("tools", []),
                "calendar_event": mcp_cal.get("result", {}).get("event"),
            },
            "output_guardrail": guard_out,
            "final_dossier": guard_out["text"],
            "evaluation": evaluation,
            "llm_usage": [usage],
            "events": [
                _event(
                    "confirm_booking",
                    "Confirmed & MCP Synced",
                    f"Receipt {receipt_code} confirmed; MCP calendar synced; Trajectory Eval {evaluation['score']}",
                    edge_from="hold_and_approve",
                    label_type="Tool Call",
                    t0=t0,
                )
            ],
        }


async def disruption_gate_node(state: TripState) -> Command[Literal["replan_flight", "__end__"]]:
    """Post-booking HITL interrupt: wait for simulated cancellation or end scenario."""
    decision = interrupt(
        {
            "type": "post_booking",
            "message": "Booking confirmed! Trigger a simulated return-flight cancellation or end scenario.",
        }
    )
    action = (decision or {}).get("action", "end_scenario")
    if action == "trigger_disruption" and int(state.get("replan_count", 0)) < 3:
        scenario = (decision or {}).get("scenario") or state.get("config", {}).get(
            "disruption_preset", "affordable_15"
        )
        event_id = (decision or {}).get("event_id")
        return Command(
            goto="replan_flight",
            update={
                "disruption_event": {
                    "scenario": scenario,
                    "event_id": event_id,
                }
            },
        )
    return Command(
        goto=END,
        update={
            "status": "completed",
            "events": [
                _event(
                    "disruption_gate",
                    "Scenario Finalized Cleanly",
                    "No further disruptions; itinerary closed.",
                    edge_from="confirm_booking",
                )
            ],
        },
    )


async def replan_flight_node(state: TripState) -> dict[str, Any]:
    """P0 Priority Preemption + A2A Delegation + Hotel Preservation."""
    t0 = time.perf_counter()
    run_id = state["run_id"]
    req_meta = state.get("disruption_event") or {}
    scenario = req_meta.get("scenario", "affordable_15")
    ev_id = req_meta.get("event_id") or f"DISR-{run_id[-4:].upper()}-{scenario}"
    ledger = BookingLedger.model_validate(state["ledger"])

    with tracer.start_as_current_span("node.replan_flight") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["langgraph-node", "pillar-3:disruption", "p0-preemption"],
            session_id=run_id,
            input_value=f"scenario={scenario}, event_id={ev_id}",
        )
        span.set_attribute("disruption.event_id", ev_id)

        if ev_id in ledger.processed_disruption_ids:
            return {
                "disruption_duplicate": True,
                "events": [
                    _event(
                        "replan_flight",
                        "Duplicate Disruption Ignored",
                        f"Disruption {ev_id} already processed (idempotent deduplication)",
                        edge_from="disruption_gate",
                        label_type="Guardrail",
                        t0=t0,
                    )
                ],
            }

        ledger.processed_disruption_ids.append(ev_id)

        # P0 Priority Preemption in Redis
        q_before, q_after = await cache_store.preempt_p0(
            run_id, f"Recover cancelled return flight ({ev_id})"
        )

        # Cancel affected flight record, preserve confirmed hotel!
        for rec in ledger.records:
            if rec.kind == "flight" and rec.status == "confirmed":
                rec.status = "cancelled"

        # A2A Agent Card discovery + Task delegation
        agent_card = await flight_client.a2a_agent_card(run_id=run_id)
        a2a_res = await flight_client.a2a_submit_task(
            run_id=run_id,
            task_id=f"A2A-{run_id[-4:].upper()}-{len(ledger.processed_disruption_ids)}",
            scenario=scenario,
        )
        rep_flight = a2a_res["artifact"]["replacement_flight"]
        credit_usd = float(a2a_res["artifact"]["airline_credit_usd"])

        event = DisruptionEvent(
            event_id=ev_id,
            affected_item_id=state["selected_flight"]["flight_id"],
            airline_credit_usd=credit_usd,
            replacement_scenario=scenario,
        )

        return {
            "status": "running",
            "disruption_duplicate": False,
            "replan_count": int(state.get("replan_count", 0)) + 1,
            "selected_flight": rep_flight,
            "ledger": ledger.model_dump(),
            "disruption_event": event.model_dump(),
            "a2a_delegation": {
                "agent_id": agent_card["agent_id"],
                "task_id": a2a_res["task_id"],
                "state": a2a_res["state"],
            },
            "priority_queue": {"before": q_before, "after": q_after},
            "react_trace": [
                _react(
                    agent="Trip Supervisor + A2A Airline Peer",
                    node="replan_flight",
                    question=f"Return flight cancelled ({ev_id}). How do we recover without losing hotel?",
                    thought="Preempt routine P2/P3 queue with P0 task, preserve HTL-SULTAN-01, delegate replacement via A2A.",
                    action="a2a.submit_task",
                    action_input={"agent_id": agent_card["agent_id"], "scenario": scenario},
                    observation=f"Replacement {rep_flight['flight_id']} (${rep_flight['price_usd']:.0f}) with ${credit_usd:.0f} credit; hotel preserved.",
                    final_answer=f"Submitting {rep_flight['flight_id']} to Budget Critic.",
                    citations=["POL-CANCEL-2026", "POL-HOTEL-2026"],
                )
            ],
            "events": [
                _event(
                    "replan_flight",
                    "Replan Flight (P0 Preemption + A2A)",
                    f"Preserved hotel; A2A returned {rep_flight['flight_id']} (${rep_flight['price_usd']:.0f}, credit -${credit_usd:.0f})",
                    edge_from="disruption_gate",
                    label_type="Edited",
                    outcome="edited",
                    t0=t0,
                )
            ],
        }


def build_travel_graph(checkpointer: Any) -> Any:
    """Assemble and compile the full Istanbul Trip & Disruption Recovery LangGraph."""
    builder = StateGraph(TripState)

    builder.add_node("intake", intake_node)
    builder.add_node("route", route_node)
    builder.add_node("ask_detail", ask_detail_node)
    builder.add_node("trip_brief", trip_brief_node)
    builder.add_node("search_flights", search_flights_node)
    builder.add_node("search_hotels", search_hotels_node)
    builder.add_node("search_guide_weather", search_guide_weather_node)
    builder.add_node("quote_and_budget", quote_and_budget_node)
    builder.add_node("shortfall_ask", shortfall_ask_node)
    builder.add_node("prepare_hold", prepare_hold_node)
    builder.add_node("hold_and_approve", hold_and_approve_node)
    builder.add_node("edit_quote", edit_quote_node)
    builder.add_node("release_hold", release_hold_node)
    builder.add_node("confirm_booking", confirm_booking_node)
    builder.add_node("disruption_gate", disruption_gate_node)
    builder.add_node("replan_flight", replan_flight_node)

    builder.add_edge(START, "intake")
    builder.add_conditional_edges("intake", route_after_intake, {"route": "route", END: END})
    builder.add_conditional_edges("route", route_after_classify, {"ask_detail": "ask_detail", "trip_brief": "trip_brief"})

    # Parallel Fan-Out from Trip Brief -> Flights, Hotels, Guide/Weather
    builder.add_edge("trip_brief", "search_flights")
    builder.add_edge("trip_brief", "search_hotels")
    builder.add_edge("trip_brief", "search_guide_weather")

    # Parallel Fan-In -> Quote & Budget Critic
    builder.add_edge("search_flights", "quote_and_budget")
    builder.add_edge("search_hotels", "quote_and_budget")
    builder.add_edge("search_guide_weather", "quote_and_budget")

    builder.add_conditional_edges(
        "quote_and_budget",
        route_after_budget,
        {"prepare_hold": "prepare_hold", "shortfall_ask": "shortfall_ask"},
    )
    builder.add_conditional_edges(
        "prepare_hold",
        route_after_prepare_hold,
        {"hold_and_approve": "hold_and_approve", END: END},
    )
    builder.add_edge("edit_quote", "prepare_hold")
    builder.add_edge("release_hold", END)
    builder.add_edge("confirm_booking", "disruption_gate")
    builder.add_conditional_edges(
        "replan_flight",
        lambda s: "disruption_gate" if s.get("disruption_duplicate") else "quote_and_budget",
        {"disruption_gate": "disruption_gate", "quote_and_budget": "quote_and_budget"},
    )

    return builder.compile(checkpointer=checkpointer)
