# `scripts/live_examples/` — Runnable Live API & Code Examples

Standalone, minimal Python scripts you can run (or open side-by-side when presenting) to see each **real** integration work via code—completely independent of the web UI and mock toggles.

## Prerequisites
- Activate the virtualenv: `source .venv/bin/activate` (or prefix `.venv/bin/python`).
- `.env` in repo root holds your keys (`GEMINI_API_KEY` for script `01`, `DUFFEL_API_KEY` for script `02`; scripts `03` and `04` need **no API keys**).
- Optional `--phoenix` flag on every script exports real OpenInference (`AGENT`, `LLM`, `RETRIEVER`, `TOOL`) spans and `tag.tags` directly to local Arize Phoenix (`http://localhost:6006`).

## Scripts

| Script | Real Integration Shown | Keys Required? | Run Command |
|---|---|---|---|
| [`01_llm_gemini_direct.py`](01_llm_gemini_direct.py) | Calls `google-genai` directly with Pydantic structured JSON output + `ThinkingConfig(include_thoughts=True)` to print Gemini's internal thoughts & token counts. | `GEMINI_API_KEY` | `.venv/bin/python scripts/live_examples/01_llm_gemini_direct.py --phoenix` |
| [`02_flights_duffel_lifecycle.py`](02_flights_duffel_lifecycle.py) | Full Duffel Flights v2 API lifecycle in pure HTTP code: `POST /air/offer_requests` (Search) -> `POST /air/orders` (`type="hold"`) -> `POST /air/payments` (Confirm) -> `POST /air/order_cancellations` + confirm (Cancel). | `DUFFEL_API_KEY` (`duffel_test_...`) | `.venv/bin/python scripts/live_examples/02_flights_duffel_lifecycle.py --phoenix` |
| [`03_weather_and_fx_live.py`](03_weather_and_fx_live.py) | Live 3-day weather forecast from **Open-Meteo** + live **Frankfurter (ECB)** currency FX conversion (`EUR -> USD, TRY`). | None | `.venv/bin/python scripts/live_examples/03_weather_and_fx_live.py --phoenix` |
| [`04_rag_and_mcp_direct.py`](04_rag_and_mcp_direct.py) | Real TF-IDF Policy RAG over `data/policies/*.md` showing `POL-BAG-2026` overriding `POL-BAG-2025`, plus JSON-RPC 2.0 MCP `tools/list` and `calendar.create_event`. | None | `.venv/bin/python scripts/live_examples/04_rag_and_mcp_direct.py --phoenix` |
