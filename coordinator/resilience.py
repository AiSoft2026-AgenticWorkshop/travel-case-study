"""Resilience Helpers: Bounded Retries, Circuit Breaker & Atomic Compensating Rollback (Pillar 5).

Learn more in the educational guide:
  docs/05-fault-tolerance.md
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypeVar

import httpx

from shared.telemetry import get_tracer, tag_span

T = TypeVar("T")
tracer = get_tracer(__name__, service_name="coordinator")


@dataclass
class SimpleCircuitBreaker:
    """Lightweight circuit breaker preventing cascading failures on dead dependencies."""

    name: str
    failure_threshold: int = 3
    failures: int = 0
    is_open: bool = False

    def record_success(self) -> None:
        self.failures = 0
        self.is_open = False

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.is_open = True


async def call_with_retry(
    operation_name: str,
    fn: Callable[[int], Awaitable[T]],
    *,
    run_id: str,
    max_retries: int = 2,
    base_delay_s: float = 0.05,
) -> tuple[T, int]:
    """Execute an async call with bounded retries and jittered backoff on 503/timeout."""
    last_exc: Exception | None = None
    with tracer.start_as_current_span(f"resilience.retry.{operation_name}") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["pillar-5:fault-tolerance", "retry", operation_name],
            session_id=run_id,
        )
        for attempt in range(1, max_retries + 2):
            try:
                result = await fn(attempt)
                span.set_attribute("retry.attempts", attempt)
                return result, attempt
            except (httpx.HTTPStatusError, httpx.RequestError, asyncio.TimeoutError) as exc:
                last_exc = exc
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                is_retryable = isinstance(exc, (httpx.RequestError, asyncio.TimeoutError)) or status_code == 503
                if not is_retryable or attempt > max_retries:
                    span.set_attribute("retry.attempts", attempt)
                    span.set_attribute("retry.exhausted", True)
                    raise
                jitter = random.uniform(0.0, 0.02)
                await asyncio.sleep(base_delay_s * attempt + jitter)

    assert last_exc is not None
    raise last_exc


async def atomic_place_holds(
    *,
    run_id: str,
    quote_version: int,
    flight_id: str,
    hotel_id: str,
    flight_client: Any,
    hotel_client: Any,
    simulate_hotel_hold_failure: bool = False,
) -> dict[str, Any]:
    """Place flight hold then hotel hold; automatically roll back flight hold if hotel fails."""
    with tracer.start_as_current_span("resilience.atomic_place_holds") as span:
        tag_span(
            span,
            kind="CHAIN",
            tags=["pillar-5:fault-tolerance", "atomic-hold", "saga"],
            session_id=run_id,
        )
        span.set_attribute("quote.version", quote_version)

        flt_op_id = f"HOLD-FLT-{run_id}-V{quote_version}"
        htl_op_id = f"HOLD-HTL-{run_id}-V{quote_version}"

        flight_hold = await flight_client.hold(
            run_id=run_id,
            flight_id=flight_id,
            quote_version=quote_version,
            operation_id=flt_op_id,
        )
        try:
            hotel_hold = await hotel_client.hold(
                run_id=run_id,
                hotel_id=hotel_id,
                quote_version=quote_version,
                operation_id=htl_op_id,
                simulate_hold_failure=simulate_hotel_hold_failure,
            )
        except Exception as exc:
            # Compensating transaction: release the already-held flight so 0 partial holds remain!
            span.set_attribute("resilience.compensating_rollback", True)
            tag_span(
                span,
                kind="CHAIN",
                tags=["pillar-5:fault-tolerance", "atomic-hold", "saga", "compensating-rollback"],
                session_id=run_id,
            )
            await flight_client.release(
                run_id=run_id,
                hold_id=flight_hold["hold_id"],
                operation_id=f"ROLLBACK-FLT-{run_id}-V{quote_version}",
            )
            raise RuntimeError(
                f"Hotel hold failed ({exc}); compensating rollback released flight hold {flight_hold['hold_id']}"
            ) from exc

        return {"flight_hold": flight_hold, "hotel_hold": hotel_hold}
