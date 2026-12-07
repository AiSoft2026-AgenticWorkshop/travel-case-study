# 05 · Fault Tolerance & Guardrails (Pillar 5)

**Code files:** [`shared/schemas.py`](../shared/schemas.py) · [`coordinator/resilience.py`](../coordinator/resilience.py) · [`coordinator/guardrails.py`](../coordinator/guardrails.py)

## 1. "Contracts Before Prompts" (Pydantic v2)
Every tool input, microservice payload, and LLM output is validated by strict Pydantic v2 models in [`shared/schemas.py`](../shared/schemas.py) (`TripBrief`, `FlightOption`, `HotelOption`, `Quote`, `BookingLedger`). Bad dates, negative amounts, or malformed LLM JSON fail immediately at the boundary instead of corrupting downstream bookings.

## 2. Bounded Retries, Backoff & Backup GDS Fallback
In [`coordinator/resilience.py`](../coordinator/resilience.py), `call_with_retry()` retries `503` or timeout errors up to `max_retries=2` with jittered exponential backoff:
- **Transient 503** (`flight_fault_mode="transient_503"`): Attempt 1 returns `503`, Attempt 2 succeeds (`IST-TK204`, `$260`).
- **Persistent 503** (`flight_fault_mode="persistent_503"`): After retries exhaust, `search_flights_node` trips the circuit breaker and falls back to **Backup GDS** (`IST-TK206-FB`, `$268`).

## 3. Fault Containment Barrier (Chapter 3, Fig. 3.7)
If the optional Weather service fails (`simulate_weather_failure=true` -> HTTP `503`), `search_guide_weather_node` catches the fault inside a containment barrier, marks `weather_degraded=True`, and continues building the quote instead of crashing the entire trip!

## 4. Atomic Multi-Service Hold + Compensating Rollback
Booking a flight and hotel across two separate microservices is a distributed transaction:
- `atomic_place_holds()` in [`coordinator/resilience.py`](../coordinator/resilience.py) holds the flight first, then the hotel.
- If the hotel hold fails (`simulate_hotel_hold_failure=true` -> HTTP `500`), it **immediately calls `flight_client.release()`** and records a `rollback` entry in `BookingLedger`, guaranteeing **zero partial bookings**.

## 5. Idempotency, Deduplication & Stale Quote Protection
- **Idempotent Confirm:** Every hold/confirm/release passes a deterministic `operation_id` (`CONFIRM-QT-...-V1`). Clicking Approve twice never creates a second booking (`confirmations_count` stays `1`).
- **Stale Version Guard:** Editing a quote increments `quote.version` (`v1 -> v2`) and supersedes the old hold. Attempting to approve `v1` returns HTTP `409 Conflict`.
- **Disruption Deduplication:** `BookingLedger.processed_disruption_ids` ignores duplicate cancellation webhooks with the same `event_id`.
- **Max-Step Limits:** LangGraph compiles with `recursion_limit=25` and `replan_count < 3` to prevent infinite replanning loops.

## 6. Authorization & PII Scrubbing Guardrails + P0 Preemption
- **Input Guardrail** (`check_input_guardrail`): blocks `export_traveler_pii` and `force_admin_refund` before any tool runs (`0` ledger writes).
- **Output Guardrail** (`scrub_and_verify_output`): redacts passport numbers, card PANs, and emails from final output and attaches verified `[POL-*]` citations.
- **P0 Preemption:** When a post-booking flight cancellation hits, `cache_store.preempt_p0()` pushes the `P0` recovery task ahead of routine `P2` lounge / `P3` sightseeing tasks.
