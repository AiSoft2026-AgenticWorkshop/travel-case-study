"""Standalone live Weather (Open-Meteo) & Currency FX (Frankfurter/ECB) API example.

No API keys needed. Run directly from repo root:
    .venv/bin/python scripts/live_examples/03_weather_and_fx_live.py
    .venv/bin/python scripts/live_examples/03_weather_and_fx_live.py --city Lisbon --amount 500 --from-currency EUR --phoenix
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CITY_COORDS = {
    "Istanbul": (41.0082, 28.9784),
    "Lisbon": (38.7223, -9.1393),
    "Antalya": (36.8969, 30.7133),
}


def main() -> int:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Fetch live 3-day weather (Open-Meteo) & live FX (Frankfurter).")
    parser.add_argument("--city", default="Istanbul", choices=tuple(CITY_COORDS.keys()))
    parser.add_argument("--amount", type=float, default=450.0, help="Amount in source currency to convert.")
    parser.add_argument("--from-currency", default="EUR", help="Source ISO currency code (e.g. EUR, GBP).")
    parser.add_argument("--phoenix", action="store_true", help="Export OTel/OpenInference spans to local Phoenix.")
    args = parser.parse_args()

    if args.phoenix and not os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip():
        os.environ["PHOENIX_COLLECTOR_ENDPOINT"] = "http://localhost:6006/v1/traces"

    from shared.telemetry import get_tracer, setup_telemetry, tag_span

    provider = setup_telemetry("live-example-weather-fx")
    tracer = get_tracer("live_example.weather_fx", service_name="live-example-weather-fx")
    session_id = "live-ex-weather-fx"
    lat, lon = CITY_COORDS[args.city]
    src_cur = args.from_currency.upper()

    print(f"=== 3. Live Weather & Currency FX ({args.city}, {args.amount} {src_cur}) ===")

    with httpx.Client(timeout=10.0, follow_redirects=True) as client, tracer.start_as_current_span("live_example.weather_fx") as root_span:
        tag_span(
            root_span,
            kind="AGENT",
            tags=["live-example", "weather", "fx"],
            session_id=session_id,
            input_value={"city": args.city, "amount": args.amount, "from_currency": src_cur},
        )

        # 1. Open-Meteo Forecast
        with tracer.start_as_current_span("open_meteo.forecast") as w_span:
            tag_span(
                w_span,
                kind="TOOL",
                tags=["live-example", "weather", "open-meteo"],
                session_id=session_id,
                input_value={"city": args.city, "lat": lat, "lon": lon},
            )
            w_resp = client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
                    "timezone": "auto",
                    "forecast_days": 3,
                },
            )
            w_resp.raise_for_status()
            daily = w_resp.json()["daily"]
            tag_span(
                w_span,
                kind="TOOL",
                tags=["live-example", "weather", "open-meteo"],
                session_id=session_id,
                output_value=daily,
            )

        # 2. Frankfurter ECB Exchange Rates
        with tracer.start_as_current_span("frankfurter.fx_rates") as fx_span:
            tag_span(
                fx_span,
                kind="TOOL",
                tags=["live-example", "fx", "frankfurter"],
                session_id=session_id,
                input_value={"amount": args.amount, "from": src_cur, "to": ["USD", "TRY"]},
            )
            fx_resp = client.get(
                "https://api.frankfurter.dev/v1/latest",
                params={"amount": args.amount, "from": src_cur, "to": "USD,TRY"},
            )
            fx_resp.raise_for_status()
            fx_data = fx_resp.json()
            tag_span(
                fx_span,
                kind="TOOL",
                tags=["live-example", "fx", "frankfurter"],
                session_id=session_id,
                output_value=fx_data,
            )

        tag_span(
            root_span,
            kind="AGENT",
            tags=["live-example", "weather", "fx"],
            session_id=session_id,
            output_value={"daily": daily, "fx": fx_data},
        )

    print(f"\n[Weather — Open-Meteo] {args.city} 3-day forecast ({w_resp.json().get('timezone')}):")
    for day, tmin, tmax, rain in zip(
        daily["time"],
        daily["temperature_2m_min"],
        daily["temperature_2m_max"],
        daily["precipitation_sum"],
    ):
        print(f"  {day}: min {tmin}°C / max {tmax}°C | rain {rain} mm")

    rates = fx_data["rates"]
    print(f"\n[FX — Frankfurter/ECB] Date={fx_data['date']} | {args.amount} {src_cur} ->")
    for cur, val in rates.items():
        print(f"  {cur}: {val:,.2f}")

    if args.phoenix:
        provider.force_flush()
        print("\nExported OpenInference spans (AGENT + 2x TOOL) to Phoenix http://localhost:6006")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
