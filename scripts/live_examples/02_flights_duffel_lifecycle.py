"""Standalone Duffel Flights v2 lifecycle example: Search -> Hold -> Confirm (Pay) -> Cancel.

Run directly from repo root:
    .venv/bin/python scripts/live_examples/02_flights_duffel_lifecycle.py
    .venv/bin/python scripts/live_examples/02_flights_duffel_lifecycle.py --only-search
    .venv/bin/python scripts/live_examples/02_flights_duffel_lifecycle.py --phoenix
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DUFFEL_BASE = "https://api.duffel.com"


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Duffel-Version": "v2",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def main() -> int:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Run real Duffel Flights v2 search, hold, pay/confirm, and cancel.")
    parser.add_argument("--origin", default=os.getenv("DUFFEL_ORIGIN_IATA", "AMS"), help="Origin IATA code.")
    parser.add_argument("--destination", default="IST", help="Destination IATA code.")
    parser.add_argument("--days-ahead", type=int, default=21, help="Days from today for outbound flight.")
    parser.add_argument("--trip-days", type=int, default=3, help="Return trip duration in days.")
    parser.add_argument("--only-search", action="store_true", help="Stop after listing live offers.")
    parser.add_argument("--skip-cancel", action="store_true", help="Keep the test order active instead of cancelling.")
    parser.add_argument("--phoenix", action="store_true", help="Export OTel/OpenInference spans to local Phoenix.")
    args = parser.parse_args()

    if args.phoenix and not os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip():
        os.environ["PHOENIX_COLLECTOR_ENDPOINT"] = "http://localhost:6006/v1/traces"

    api_key = os.getenv("DUFFEL_API_KEY", "").strip()
    if not api_key:
        print("ERROR: DUFFEL_API_KEY is not set in environment or .env", file=sys.stderr)
        return 1

    from shared.telemetry import get_tracer, setup_telemetry, tag_span

    provider = setup_telemetry("live-example-duffel")
    tracer = get_tracer("live_example.duffel", service_name="live-example-duffel")
    session_id = "live-ex-duffel"

    dep_date = (date.today() + timedelta(days=args.days_ahead)).isoformat()
    ret_date = (date.today() + timedelta(days=args.days_ahead + args.trip_days)).isoformat()
    headers = _headers(api_key)

    print(f"=== 2. Duffel Flights v2 Live Lifecycle ({args.origin} <-> {args.destination}, {dep_date}..{ret_date}) ===")

    with httpx.Client(timeout=15.0) as client, tracer.start_as_current_span("live_example.duffel_lifecycle") as root_span:
        tag_span(
            root_span,
            kind="AGENT",
            tags=["live-example", "duffel", "flights-lifecycle"],
            session_id=session_id,
            input_value=f"{args.origin}->{args.destination} {dep_date}..{ret_date}",
        )

        # Step 1: Search Offer Requests
        with tracer.start_as_current_span("duffel.search") as search_span:
            tag_span(
                search_span,
                kind="TOOL",
                tags=["live-example", "duffel", "search"],
                session_id=session_id,
                input_value={"origin": args.origin, "destination": args.destination, "dep": dep_date, "ret": ret_date},
            )
            search_resp = client.post(
                f"{DUFFEL_BASE}/air/offer_requests",
                params={"return_offers": "true"},
                headers=headers,
                json={
                    "data": {
                        "slices": [
                            {"origin": args.origin, "destination": args.destination, "departure_date": dep_date},
                            {"origin": args.destination, "destination": args.origin, "departure_date": ret_date},
                        ],
                        "passengers": [{"type": "adult"}],
                        "cabin_class": "economy",
                    }
                },
            )
            search_resp.raise_for_status()
            req_data = search_resp.json()["data"]
            offers = req_data.get("offers", [])
            offers.sort(
                key=lambda o: (
                    (o.get("owner") or {}).get("iata_code") != "ZZ",
                    bool(o.get("payment_requirements", {}).get("requires_instant_payment", True)),
                    float(o.get("total_amount", 999999)),
                )
            )
            top_offers = offers[:5]
            tag_span(
                search_span,
                kind="TOOL",
                tags=["live-example", "duffel", "search"],
                session_id=session_id,
                output_value=[
                    {
                        "id": o["id"],
                        "airline": (o.get("owner") or {}).get("name"),
                        "total": f"{o['total_currency']} {o['total_amount']}",
                        "hold_eligible": not bool(o.get("payment_requirements", {}).get("requires_instant_payment", True)),
                    }
                    for o in top_offers
                ],
            )

        print(f"\n[1/4 SEARCH] Found {len(offers)} offers (showing top {len(top_offers)}):")
        for idx, o in enumerate(top_offers, 1):
            airline = (o.get("owner") or {}).get("name", "Unknown")
            instant = bool(o.get("payment_requirements", {}).get("requires_instant_payment", True))
            print(f"  {idx}. {o['id']} | {airline} | {o['total_currency']} {o['total_amount']} | hold_eligible={not instant}")

        if args.only_search or not top_offers:
            if args.phoenix:
                provider.force_flush()
            return 0

        chosen = next(
            (o for o in top_offers if not bool(o.get("payment_requirements", {}).get("requires_instant_payment", True))),
            None,
        )
        if not chosen:
            print("\nNo hold-eligible offers returned in this query; try another route/date.")
            return 0

        passengers = chosen.get("passengers") or req_data.get("passengers") or []
        passenger_id = passengers[0]["id"]

        # Step 2: Create Hold Order
        with tracer.start_as_current_span("duffel.hold") as hold_span:
            tag_span(
                hold_span,
                kind="TOOL",
                tags=["live-example", "duffel", "hold"],
                session_id=session_id,
                input_value={"offer_id": chosen["id"], "type": "hold"},
            )
            hold_resp = client.post(
                f"{DUFFEL_BASE}/air/orders",
                headers=headers,
                json={
                    "data": {
                        "type": "hold",
                        "selected_offers": [chosen["id"]],
                        "passengers": [
                            {
                                "id": passenger_id,
                                "title": "ms",
                                "given_name": "Leyla",
                                "family_name": "Demir",
                                "gender": "f",
                                "born_on": "1994-05-10",
                                "email": "leyla.demir@example.com",
                                "phone_number": "+31201234567",
                            }
                        ],
                    }
                },
            )
            if not hold_resp.is_success:
                print(f"HOLD FAILED ({hold_resp.status_code}): {hold_resp.text}", file=sys.stderr)
            hold_resp.raise_for_status()
            order = hold_resp.json()["data"]
            order_id = order["id"]
            booking_ref = order.get("booking_reference")
            total_amount = str(order["total_amount"])
            total_currency = str(order["total_currency"])
            tag_span(
                hold_span,
                kind="TOOL",
                tags=["live-example", "duffel", "hold"],
                session_id=session_id,
                output_value={"order_id": order_id, "booking_reference": booking_ref, "amount": f"{total_currency} {total_amount}"},
            )

        print(f"\n[2/4 HOLD] Created Duffel hold order_id={order_id} PNR={booking_ref} ({total_currency} {total_amount})")

        # Step 3: Confirm / Pay Hold Order via Duffel Balance
        with tracer.start_as_current_span("duffel.confirm_pay") as pay_span:
            tag_span(
                pay_span,
                kind="TOOL",
                tags=["live-example", "duffel", "confirm"],
                session_id=session_id,
                input_value={"order_id": order_id, "amount": total_amount, "currency": total_currency},
            )
            pay_resp = client.post(
                f"{DUFFEL_BASE}/air/payments",
                headers=headers,
                json={
                    "data": {
                        "order_id": order_id,
                        "payment": {
                            "type": "balance",
                            "amount": total_amount,
                            "currency": total_currency,
                        },
                    }
                },
            )
            if not pay_resp.is_success:
                print(f"PAY FAILED ({pay_resp.status_code}): {pay_resp.text}", file=sys.stderr)
            pay_resp.raise_for_status()
            payment = pay_resp.json()["data"]
            tag_span(
                pay_span,
                kind="TOOL",
                tags=["live-example", "duffel", "confirm"],
                session_id=session_id,
                output_value={"payment_id": payment.get("id"), "status": "paid", "pnr": booking_ref},
            )

        print(f"[3/4 CONFIRM] Paid order {order_id} via Duffel balance -> payment_id={payment.get('id')} PNR={booking_ref}")

        if args.skip_cancel:
            if args.phoenix:
                provider.force_flush()
            return 0

        # Step 4: Two-step Cancellation (Quote -> Confirm)
        with tracer.start_as_current_span("duffel.cancel") as cancel_span:
            tag_span(
                cancel_span,
                kind="TOOL",
                tags=["live-example", "duffel", "cancel"],
                session_id=session_id,
                input_value={"order_id": order_id},
            )
            c_quote = client.post(
                f"{DUFFEL_BASE}/air/order_cancellations",
                headers=headers,
                json={"data": {"order_id": order_id}},
            )
            if not c_quote.is_success:
                print(f"CANCEL QUOTE FAILED ({c_quote.status_code}): {c_quote.text}", file=sys.stderr)
            c_quote.raise_for_status()
            cancel_obj = c_quote.json()["data"]
            cancel_id = cancel_obj["id"]

            c_confirm = client.post(
                f"{DUFFEL_BASE}/air/order_cancellations/{cancel_id}/actions/confirm",
                headers=headers,
                json={},
            )
            if not c_confirm.is_success:
                print(f"CANCEL CONFIRM FAILED ({c_confirm.status_code}): {c_confirm.text}", file=sys.stderr)
            c_confirm.raise_for_status()
            confirmed_cancel = c_confirm.json()["data"]
            tag_span(
                cancel_span,
                kind="TOOL",
                tags=["live-example", "duffel", "cancel"],
                session_id=session_id,
                output_value={
                    "cancellation_id": cancel_id,
                    "refund_amount": confirmed_cancel.get("refund_amount"),
                    "confirmed_at": confirmed_cancel.get("confirmed_at"),
                },
            )
            tag_span(
                root_span,
                kind="AGENT",
                tags=["live-example", "duffel", "flights-lifecycle"],
                session_id=session_id,
                output_value=json.dumps({"order_id": order_id, "pnr": booking_ref, "cancellation_id": cancel_id}),
            )

        print(
            f"[4/4 CANCEL] Cancelled order {order_id} -> cancellation_id={cancel_id}, "
            f"refund={confirmed_cancel.get('refund_currency', total_currency)} {confirmed_cancel.get('refund_amount')}"
        )

    if args.phoenix:
        provider.force_flush()
        print("\nExported OpenInference spans (AGENT + 4x TOOL) to Phoenix http://localhost:6006")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
