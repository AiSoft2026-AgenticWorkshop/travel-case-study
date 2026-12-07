# Istanbul Trip & Disruption Recovery — Production Multi-Agent Case Study

A clean, beginner-friendly, **real** multi-agent implementation of the **Istanbul Trip & Disruption Recovery** case study from **AISoft 2026 Workshop — Chapter 3 (Production Engineering Standards)**.

It upgrades an ad-hoc notebook script across all **5 Production Pillars**:
1. **Observability:** End-to-end **OpenTelemetry** distributed tracing across 4 Python services into **Jaeger UI**, plus a 5-invariant **Trajectory Evaluator**.
2. **Explainability:** Auditable **ReAct** (`Question -> Thought -> Action -> Observation -> Final Answer`) decision trails + real local **TF-IDF RAG** over `data/policies/*.md` with authority/date conflict resolution.
3. **Isolation:** 6-container **Docker Compose** architecture separating the orchestration "Brain" (`coordinator`) from isolated "Hands" (`flight-service` + A2A, `hotel-service`, `guide-weather-service` + RAG + MCP), plus `redis` and `jaeger`. Also runs locally in one command via `SERVICE_MODE=local`.
4. **Scalability:** Async FastAPI + **LangGraph** parallel fan-out + persistent SQLite checkpointing (`AsyncSqliteSaver`) + **Redis** caching & P0 preemption queue + **Context Pruning** + **Smart Model Routing** (Fast tier vs Reasoning tier).
5. **Fault Tolerance & Guardrails:** Strict Pydantic v2 contracts ("Contracts Before Prompts"), bounded retries, Backup GDS fallback (`IST-TK206-FB`), Weather Fault Containment Barrier, atomic hold with compensating rollback, idempotent confirmations, stale quote-version protection, PII scrubbing, and Human-in-the-Loop (HITL) interrupts.

---

## Workflow & 6-Container Architecture

```mermaid
flowchart LR
    Req([Request]) --> Route{Route}
    Route -->|missing| Ask[Ask Detail - HITL]
    Ask -->|answered| Brief[Trip Brief]
    Route -->|plan| Brief
    Brief --> Flt[Flights + Retry/Fallback]
    Brief --> Htl[Hotels + Sold-out Fallback]
    Brief --> Guide[Guide, Weather & RAG]
    Flt --> Quote{Quote & Budget Critic}
    Htl --> Quote
    Guide --> Quote
    Quote -->|over cap| Short[Shortfall Ask - HITL]
    Short -->|raised| Quote
    Quote -->|within cap| Hold{Prepare Hold & Approve - HITL}
    Hold -->|edit| Edit[Edit Quote -$15] --> Hold
    Hold -->|reject| Rel([Release Hold])
    Hold -->|approve| Conf[Confirmed + MCP Sync]
    Conf --> Dis{Disruption? - HITL}
    Dis -->|cancelled| Rep[Replan Flight via P0 + A2A] --> Quote
```

---

## 2-Minute Quick Start

### Option A — Full 6-Container Stack with Docker Compose (Recommended)

Includes **Jaeger UI** (`http://localhost:16686`) and **Redis** out of the box:

```bash
cp .env.example .env
docker compose up -d --build
```

Open:
- **Interactive Case Study Dashboard:** http://localhost:8000
- **Jaeger Distributed Trace UI:** http://localhost:16686

Stop cleanly:
```bash
docker compose down -v
```

### Option B — Local Python (Zero Docker Required)

Runs the exact same microservices in-process via `httpx.ASGITransport` (`SERVICE_MODE=local`):

```bash
cp .env.example .env
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Start the Web Dashboard & API
uvicorn coordinator.main:app --reload --port 8000
```

Or run the beginner terminal walkthrough:
```bash
python scripts/demo_cli.py --scenario disruption-25
```

---

## Switching from Demo Mode (`mock`) to Real LLMs (Gemini / OpenAI)

By default, `.env` uses `LLM_PROVIDER=mock` so anyone can clone and test every workflow path with **zero API keys**. To use a real LLM:

1. Open `.env` and set:
   ```env
   LLM_PROVIDER=gemini
   GEMINI_API_KEY=your-real-gemini-api-key
   FAST_MODEL=gemini-2.5-flash
   REASONING_MODEL=gemini-2.5-pro
   ```
   *(Or set `LLM_PROVIDER=openai` with `OPENAI_API_KEY=...` and optional `OPENAI_BASE_URL=http://localhost:11434/v1` for local Ollama.)*
2. Restart the server or `docker compose up -d --build`.

---

## 6 Hands-On Experiments to Try in the Dashboard

1. **Happy Path & Disruption Recovery (`+$15 -> $595`):** Run with default `$600` cap -> Approve Quote v1 (`$580`) -> Trigger Return Flight Cancellation -> Observe P0 Priority Queue preemption, hotel `HTL-SULTAN-01` preservation, and A2A replacement (`$595 <= $600`).
2. **Budget Shortfall & Raising Cap (`+$25 -> $605`):** Switch disruption preset to `+$25 net -> $605` -> Approve v1 -> Trigger Cancellation -> Observe `Shortfall Ask` HITL pause -> Raise cap to `$605` -> Approve v2.
3. **Fault Containment & Retry/Fallback:** Set Flight Fault Mode to `Persistent 503` and check `Simulate Weather 503` -> Observe Backup GDS fallback (`IST-TK206-FB`, `$268`) while weather failure is isolated cleanly without crashing the trip!
4. **Atomic Compensating Rollback:** Check `Simulate Hotel Hold 500` -> Observe the flight hold being placed and immediately rolled back when the hotel hold fails (zero partial bookings).
5. **Distributed Tracing in Jaeger & Redis Cache Hit:** Run the same search twice in Docker Compose, then open http://localhost:16686 (`service=coordinator`) to compare the first run (HTTP spans across 4 containers) with the second run (`cache.hit=true`).
6. **Guardrails & Idempotency:** Select `Restricted: export_traveler_pii` to see the Input Guardrail block before any ledger write, or click `Test Stale v1 Approval` after editing a quote (`409` blocked).

---

## Educational Documentation (`docs/`)

Every module in the codebase links directly to its companion guide in [`docs/`](docs/README.md):

| Guide | Topic & Chapter 3 Pillar | Key Code Files |
| --- | --- | --- |
| [Learning Hub](docs/README.md) | Reading order & curated external resources | — |
| [01 · Observability](docs/01-observability.md) | OpenTelemetry spans, Jaeger UI & 5-invariant Trajectory Eval | [`shared/telemetry.py`](shared/telemetry.py), [`coordinator/evaluator.py`](coordinator/evaluator.py) |
| [02 · Explainability](docs/02-explainability.md) | Auditable ReAct trails & TF-IDF RAG conflict resolution | [`services/guide_weather_service/rag.py`](services/guide_weather_service/rag.py) |
| [03 · Isolation & Protocols](docs/03-isolation-docker.md) | Dockerfiles, non-root containers, MCP JSON-RPC & A2A | [`docker-compose.yml`](docker-compose.yml), [`coordinator/service_clients.py`](coordinator/service_clients.py) |
| [04 · Scalability](docs/04-scalability.md) | Async fan-out, Redis cache, Context Pruning & Model Routing | [`coordinator/llm_router.py`](coordinator/llm_router.py), [`coordinator/cache_store.py`](coordinator/cache_store.py) |
| [05 · Fault Tolerance](docs/05-fault-tolerance.md) | Pydantic contracts, retries, rollback, guardrails & idempotency | [`shared/schemas.py`](shared/schemas.py), [`coordinator/resilience.py`](coordinator/resilience.py), [`coordinator/guardrails.py`](coordinator/guardrails.py) |
| [06 · LangGraph Walkthrough](docs/06-langgraph-walkthrough.md) | State reducers, parallel fan-out/in & HITL `interrupt()` | [`coordinator/state.py`](coordinator/state.py), [`coordinator/graph.py`](coordinator/graph.py) |
