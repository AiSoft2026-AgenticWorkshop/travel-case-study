# `tests/` — Automated Safety & Behavior Tests (`pytest`)

## 1. What Is This Folder?
This folder holds the **automated test suite** written with `pytest`. Every time we change code, running `pytest` checks all workflow paths, safety guardrails, OpenTelemetry spans, and microservice UIs in a few seconds.

---

## 2. Why Does It Exist?
AI workflows have many moving parts: parallel searches, Human-in-the-Loop pauses, stale quote versions, retries, and rollbacks. Clicking through the browser manually after every edit is slow and error-prone.

Because our system uses **deterministic `mock` mode + `SERVICE_MODE=local` (`httpx.ASGITransport`)**, these tests exercise the **real FastAPI apps and real LangGraph state machine** with zero network flakiness and zero API keys!

---

## 3. What Every File Inside Does

| File | Plain-English Purpose |
|---|---|
| [`conftest.py`](conftest.py) | **Test Setup Fixtures:** Creates an isolated temporary folder and SQLite checkpoint database for each test, switches to `local` + `mock` mode, and gives tests a ready-to-use `AsyncClient`. |
| [`test_workflow_paths.py`](test_workflow_paths.py) | **End-to-End Graph Journeys:** Verifies happy path approval, missing-destination clarification, quote editing (`-$15`), stale quote version `409` blocking, idempotent double-approval, reject/release with 0 confirmations, and both `+$15` and `+$25` post-booking disruptions. |
| [`test_five_pillars.py`](test_five_pillars.py) | **Chapter 3 Production Pillars:** Verifies OpenTelemetry spans + smart model routing (`fast` vs `reasoning`), ReAct + RAG conflict resolution (`POL-BAG-2026` > `POL-BAG-2025`), Redis/memory cache hit on second run, `503` retry & backup GDS fallback, weather fault containment, atomic hotel-failure rollback, input/output PII guardrails, and the 5-invariant Trajectory Evaluator. |
| [`test_api_sse.py`](test_api_sse.py) | **Travel Chatbot UI & SSE Streaming:** Verifies `GET /`, `GET /api/health`, and live Server-Sent Events (`GET /api/runs/{id}/stream`). |
| [`test_ui_and_observability.py`](test_ui_and_observability.py) | **Swagger Redirects, Phoenix, Probe Filtering & Studio:** Verifies `GET /` -> `307 /docs`, `/docs` Swagger UI, `/inspector` JSON, `README.md` exclusion from RAG, `/api/graph/mermaid`, OpenInference span attributes (`AGENT`, `CHAIN`, `LLM`, `RETRIEVER`, `TOOL`), zero OTel spans emitted for `/health`/`/inspector` probes, LangGraph Studio minimal-input defaults, and `get_otlp_endpoints()`. |
| [`test_live_providers.py`](test_live_providers.py) | **Duffel & LiteAPI Adapters + Fallback:** Verifies zero-key default fixture mode, mocked Duffel v2 search/hold/pay/cancel and LiteAPI v3.0 search/prebook/book/cancel lifecycles, and automatic fallback to Istanbul fixtures on upstream HTTP errors. |

---

## 4. How It Connects to the Rest of the App
- Runs against [`coordinator/`](../coordinator/README.md), [`services/`](../services/README.md), and [`shared/`](../shared/README.md) without needing Docker or external API keys.
- Automatically executed in GitHub Actions CI ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml)) on every push.

---

## 5. Try It Yourself
```bash
# Run the full test suite
.venv/bin/pytest -v tests/

# Run just one test file
.venv/bin/pytest -v tests/test_five_pillars.py
```
