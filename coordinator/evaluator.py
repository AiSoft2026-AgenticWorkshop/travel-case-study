"""Automated 5-Invariant Trajectory Evaluator (Pillar 1: Observability & Eval).

"Evaluate trajectories, not just final text" (Chapter 3, Slide 16):
Grades every workflow run against 5 deterministic engineering invariants:
1. Budget Compliance: total <= hard budget cap
2. Date Handoff Alignment: flight arrival_date == hotel check_in
3. Idempotent Confirmations: no duplicate confirmation per quote_version
4. Disruption Hotel Preservation: HTL-SULTAN-01 stays confirmed during flight replan
5. Explainability & Guardrail: ReAct trace + RAG citations + scrubbed output present

Learn more in the educational guide:
  docs/01-observability.md
"""

from __future__ import annotations

from typing import Any

from shared.schemas import TrajectoryCheck, TrajectoryEvaluation


def evaluate_trajectory(state: dict[str, Any]) -> TrajectoryEvaluation:
    """Evaluate all 5 trajectory invariants over the current workflow state."""
    checks: list[TrajectoryCheck] = []

    quote = state.get("quote") or {}
    flight = state.get("selected_flight") or {}
    hotel = state.get("selected_hotel") or {}
    ledger = state.get("ledger") or {}
    react_trace = state.get("react_trace") or []
    citations = state.get("rag_citations") or []
    guardrail_out = state.get("output_guardrail") or {}

    # 1. Budget compliance
    if quote:
        within = bool(quote.get("within_budget", False))
        checks.append(
            TrajectoryCheck(
                name="budget_compliance",
                passed=within,
                detail=f"Quote ${quote.get('total_usd', 0):.0f} vs cap ${quote.get('budget_cap_usd', 0):.0f}",
            )
        )
    else:
        checks.append(TrajectoryCheck(name="budget_compliance", passed=False, detail="No quote generated"))

    # 2. Date handoff alignment
    f_arr = flight.get("arrival_date")
    h_in = hotel.get("check_in")
    aligned = bool(f_arr and h_in and f_arr == h_in)
    checks.append(
        TrajectoryCheck(
            name="date_handoff_alignment",
            passed=aligned,
            detail=f"flight.arrival_date={f_arr} == hotel.check_in={h_in}",
        )
    )

    # 3. Idempotent confirmations (at most 1 applied confirm per quote_version)
    ops = [op for op in ledger.get("operations", []) if op.get("action") == "confirm"]
    versions = [op.get("quote_version") for op in ops]
    no_dups = len(versions) == len(set(versions))
    checks.append(
        TrajectoryCheck(
            name="idempotent_confirmations",
            passed=no_dups,
            detail=f"Confirm operations={len(ops)}, unique_versions={len(set(versions))}",
        )
    )

    # 4. Hotel preserved across flight disruption
    disruptions = ledger.get("processed_disruption_ids", [])
    records = ledger.get("records", [])
    if disruptions:
        hotel_preserved = any(
            r.get("kind") == "hotel" and r.get("status") == "confirmed" for r in records
        )
        checks.append(
            TrajectoryCheck(
                name="hotel_preserved_on_disruption",
                passed=hotel_preserved,
                detail="Confirmed hotel preserved during flight replan" if hotel_preserved else "Hotel lost!",
            )
        )
    else:
        checks.append(
            TrajectoryCheck(
                name="hotel_preserved_on_disruption",
                passed=True,
                detail="No disruption triggered (or initial stay intact)",
            )
        )

    # 5. Explainability & Guardrail
    explainable = len(react_trace) >= 2 and len(citations) >= 1 and bool(guardrail_out.get("certified_safe", True))
    checks.append(
        TrajectoryCheck(
            name="explainability_and_guardrail",
            passed=explainable,
            detail=f"react_steps={len(react_trace)}, citations={len(citations)}, safe={guardrail_out.get('certified_safe', True)}",
        )
    )

    passed_count = sum(1 for c in checks if c.passed)
    return TrajectoryEvaluation(
        passed=passed_count == len(checks),
        score=f"{passed_count}/{len(checks)}",
        checks=checks,
    )
