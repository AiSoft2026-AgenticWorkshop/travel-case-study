# 01 · Observability & Trajectory Evaluation (Pillar 1)

**Code files:** [`shared/telemetry.py`](../shared/telemetry.py) · [`coordinator/evaluator.py`](../coordinator/evaluator.py)

## 1. The Ad-Hoc Trap: Raw `print()` Logs
In a single notebook script, `print("Searching flights...")` feels enough. Once you split an agent into parallel branches and 4 separate microservices, `print()` logs interleave out of order across terminals. You cannot tell:
- **Where** a prompt or API call failed,
- **Why** latency spiked (was it the LLM, the flight GDS, or a retry?),
- **Which** step burned your token budget.

## 2. The Production Standard: OpenTelemetry Spans
OpenTelemetry records a **Trace** (one end-to-end user run) made of nested **Spans** (individual operations like `node.search_flights`, `llm.call`, or `POST /search`).

### How Cross-Container Tracing Works (`W3C traceparent`)
Look at [`shared/telemetry.py`](../shared/telemetry.py):
1. When `coordinator` calls `flight-service`, [`coordinator/service_clients.py`](../coordinator/service_clients.py) calls `inject_trace_headers()`. That adds an HTTP header like:
   ```text
   traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01
   ```
2. Inside `flight-service`, `install_fastapi_tracing_middleware()` extracts that header and starts its `POST /search` span as a **child** of the coordinator's span.
3. Both containers export their spans over OTLP HTTP (`http://jaeger:4318/v1/traces` and `http://phoenix:6006/v1/traces`) to **Jaeger** and **Arize Phoenix** simultaneously!

> **Beginner Tip:** Even if you run locally without Docker (`OTEL_EXPORTER_OTLP_ENDPOINT` and `PHOENIX_COLLECTOR_ENDPOINT` empty), `InMemorySpanRecorder` in `shared/telemetry.py` captures every workflow span so `GET /api/runs/{run_id}/trace` still returns the full span waterfall. `_IgnoreProbesSampler` automatically drops `/health`, `/api/health`, `/inspector`, and `/` probe spans so traces stay clean.

## 3. Jaeger vs. Arize Phoenix (Infrastructure vs. AI Observability)
- **Jaeger (`http://localhost:16686`):** Best for **distributed systems** debugging—HTTP calls across `coordinator -> flight-service / hotel-service / guide-weather-service`, 503 retries, and rollback latency.
- **Arize Phoenix (`http://localhost:6006`):** Built on OpenTelemetry + **OpenInference** semantic attributes (`openinference.span.kind` = `AGENT`, `CHAIN`, `LLM`, `RETRIEVER`, `TOOL`). In Phoenix you can inspect:
  - LLM tier routing (`llm.model_name`, `llm.token_count.*`, `llm.input_messages.*`, `llm.output_messages.*`) even in `mock` mode.
  - **RAG Retriever spans** (`retrieval.documents.0.document.id`, scores, and policy excerpts from `data/policies/*.md`).

## 4. Step-by-Step: Inspecting a Trace in Jaeger & Phoenix
1. Start the stack: `docker compose up -d --build`
2. Run a trip on http://localhost:8000 and click **Arize Phoenix ↗** or **Jaeger Trace ↗** under the assistant's reply (or open **Real Tools ▾** in the header).
3. Click **Inspect in Jaeger UI** (http://localhost:16686) or **Inspect in Arize Phoenix** (http://localhost:6006, project `travel-case-study`).
4. In Jaeger, select Service = `coordinator` -> Click **Find Traces** to inspect:
   - `llm.tier`, `llm.model`, `llm.prompt_tokens`, `llm.cost_usd`
   - `context.pruned_tokens`
   - `cache.hit` (`false` on run 1, `true` on run 2!)
   - `retry.attempts` and `resilience.fallback_provider` when faults are injected.

## 5. Evaluating Trajectories, Not Just Final Text
Checking only the final Markdown summary can miss silent bugs (e.g., an agent overspent the `$600` budget or booked a hotel on the wrong date).

[`coordinator/evaluator.py`](../coordinator/evaluator.py) grades every completed booking against **5 deterministic invariants**:
1. `budget_compliance` — `total_usd <= budget_cap_usd`
2. `date_handoff_alignment` — `flight.arrival_date == hotel.check_in`
3. `idempotent_confirmations` — at most 1 confirmation per `quote_version`
4. `hotel_preserved_on_disruption` — `HTL-SULTAN-01` stays `confirmed` if a flight cancels
5. `explainability_and_guardrail` — ReAct trace, RAG citations, and PII output check all present.
