# Istanbul Trip & Disruption Recovery — Production Multi-Agent Case Study

Welcome! This project is a clean, beginner-friendly, **real** multi-agent travel planner built for the **AISoft 2026 Workshop (Chapter 3 — Production Engineering Standards)**.

> **New to coding, Docker, or AI agents?** You are in the right place!
> You do **not** need any paid API keys to run this project—it works out of the box in **Demo Mode (`LLM_PROVIDER=mock`)**, and every file includes links to plain-English guides in [`docs/`](docs/README.md).

---

## What Does This App Do?

Imagine asking an AI travel agent: *"Plan a 3-day Istanbul trip under $600 with history and street food."*
Instead of a single fragile script, this app coordinates **4 isolated services** using **LangGraph** to:
1. Validate your request (and pause to ask if the destination is missing).
2. Search **Flights**, **Hotels**, and **Guide/Weather/Policies** in parallel.
3. Audit dates, Tuesday museum closures, and your hard `$600` budget cap.
4. Place atomic holds and pause for **Human-in-the-Loop (HITL)** approval before spending money.
5. Recover automatically if your return flight is cancelled after booking—preserving your confirmed hotel and rebooking via an external **A2A** airline agent.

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

### The 5 Production Pillars (Chapter 3)
1. **Observability:** End-to-end **OpenTelemetry** distributed tracing across 4 Python services into **Jaeger UI** (`:16686`) and **Arize Phoenix** (`:6006`, OpenInference), plus a 5-invariant **Trajectory Evaluator**.
2. **Explainability:** Auditable **ReAct** (`Question -> Thought -> Action -> Observation -> Final Answer`) decision trails + real local **TF-IDF RAG** over [`data/policies/*.md`](data/policies/POL-BAG-2026.md) with authority/date conflict resolution.
3. **Isolation:** 8-container **Docker Compose** architecture separating the orchestration "Brain" (`coordinator`) from isolated "Hands" (`flight-service` + A2A, `hotel-service`, `guide-weather-service` + RAG + MCP), plus `redis`, `redis-ui`, `jaeger`, and `phoenix`. Every microservice also exposes its own live Inspector UI (`:8001`, `:8002`, `:8003`). Also runs locally without Docker via `SERVICE_MODE=local`.
4. **Scalability:** Async FastAPI + **LangGraph** parallel fan-out + persistent SQLite checkpointing (`AsyncSqliteSaver`) + **Redis** caching & P0 preemption queue + **Context Pruning** + **Smart Model Routing** (Fast tier vs Reasoning tier).
5. **Fault Tolerance & Guardrails:** Strict Pydantic v2 contracts ("Contracts Before Prompts"), bounded retries, Backup GDS fallback (`IST-TK206-FB`), Weather Fault Containment Barrier, atomic hold with compensating rollback, idempotent confirmations, stale quote-version protection, PII scrubbing, and HITL interrupts.

---

## Step-by-Step Setup for Beginners

### Step 0: Prerequisites (Choose One Path)

You only need **Path A** (Docker Desktop — easiest, includes Jaeger, Arize Phoenix, Redis UI & per-service UIs) **OR** **Path B** (Python — no Docker required).

| Tool | Required For | Check If Installed | Download Link |
| --- | --- | --- | --- |
| **Git** *(optional)* | Downloading the code | `git --version` | https://git-scm.com/downloads |
| **Docker Desktop** | **Path A** (Full 8-container stack) | `docker --version` | https://www.docker.com/products/docker-desktop/ |
| **Python 3.11+** | **Path B** (Local Python only) | `python3 --version` *(macOS/Linux)* or `python --version` *(Windows)* | https://www.python.org/downloads/ |

---

### Step 1: Download the Code

Open your terminal (**Terminal** on macOS/Linux, or **PowerShell** on Windows) and run:

```bash
git clone https://github.com/AiSoft2026-AgenticWorkshop/travel-case-study.git
cd travel-case-study
```

> **Don't have Git?** On the GitHub page, click the green **`<> Code`** button -> **Download ZIP**, unzip it, and `cd` into the unzipped `travel-case-study` folder.

---

### Step 2: Create Your `.env` File

`.env` is a local settings file (ignored by Git so you never accidentally upload secret keys). Create yours from the template:

**macOS / Linux:**
```bash
cp .env.example .env
```

**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
```

*(You do not need to edit `.env` yet—Demo Mode works with zero changes!)*

---

### Step 3: Run the Project (Pick Path A or Path B)

#### Path A — Full 8-Container Stack with Docker Compose (Recommended)

This starts all 4 Python services (each with its own live Web UI) plus **Redis + Redis UI**, **Jaeger UI**, and **Arize Phoenix AI Trace UI**.

1. Make sure **Docker Desktop** is open and running.
2. Start everything:
   ```bash
   docker compose up -d --build
   ```
   *(The first build takes ~2–4 minutes while downloading Python, Redis, Jaeger, and Phoenix images. Subsequent starts take a few seconds.)*
3. Check that all 8 containers are running:
   ```bash
   docker compose ps
   ```
4. Open the **Mission Control** UIs in your browser:

| Service / UI | URL | What You Can Inspect |
|---|---|---|
| **Coordinator Dashboard ("Brain")** | http://localhost:8000 | Scenario controls, live SSE workflow graph, HITL approval, ReAct/RAG/Eval tabs, compiled LangGraph Mermaid view |
| **Flight & A2A Inspector** | http://localhost:8001 | Container-local holds, 503 fault counter, idempotent ops, A2A Agent Card (`/.well-known/agent.json`) & quote tester |
| **Hotel & Rollback Inspector** | http://localhost:8002 | Room inventory, held/confirmed/rolled-back holds, simulated 500 atomic rollback monitor |
| **Guide, Policy RAG & MCP Explorer** | http://localhost:8003 | Interactive TF-IDF Policy RAG playground, MCP `tools/list`, live persisted calendar events |
| **Redis Commander UI** | http://localhost:8081 | Live `cache:*` keys with TTL countdowns and `queue:p0` preemption entries |
| **Jaeger Trace UI** | http://localhost:16686 | Cross-container HTTP waterfall via W3C `traceparent` |
| **Arize Phoenix AI Trace UI** | http://localhost:6006 | OpenInference LLM routing (`fast` vs `reasoning`), RAG retrieved documents, tool calls |
| **LangGraph Studio *(optional)*** | http://127.0.0.1:2024 | Interactive graph debugger & checkpoint time-travel (`pip install -e ".[studio]" && langgraph dev`) |

5. When you are done, stop and clean up containers:
   ```bash
   docker compose down -v
   ```

#### Path B — Local Python (No Docker Required)

Runs the exact same 3 microservices in-process via `httpx.ASGITransport` (`SERVICE_MODE=local`).

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Start the Web Dashboard & API
uvicorn coordinator.main:app --reload --port 8000
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Start the Web Dashboard & API
uvicorn coordinator.main:app --reload --port 8000
```

Then open http://localhost:8000 in your browser!

**Want to run in your terminal without a browser, or run the automated tests?** (With `.venv` activated):
```bash
# Run the beginner terminal walkthrough
python scripts/demo_cli.py --scenario disruption-25

# Run all 24 automated tests
pytest -v tests/
```

---

## Your First 3-Minute Walkthrough

Once http://localhost:8000 is open:

1. Leave the default request (`Plan a 3-day Istanbul trip under $600 with history and street food.`) and click **Run Case Study**.
2. Notice the graph pauses at **Hold & Approve** (`$580 <= $600` cap, `$20` margin).
3. Click **Approve Quote v1** -> a receipt (`RCPT-...`) is issued and synced via MCP to `data/calendar_events.json`.
4. Click **Trigger Return Flight Cancellation** -> watch `Replan Flight` preserve hotel `HTL-SULTAN-01`, preempt the `P0` queue, and rebook via A2A (`$595`).
5. Click **Approve Quote v2**, then **End Scenario Cleanly**.
6. Explore the **5 Tabs** below the graph:
   - **Itinerary & Ledger:** Quote versions, holds, MCP calendar event, and PII-scrubbed dossier.
   - **Explainability (ReAct & RAG):** Specialist `Question -> Thought -> Action -> Observation -> Final Answer` trails and `[POL-BAG-2026]` / `[POL-MUSEUM-2026]` citations.
   - **Observability (Jaeger & Phoenix):** Span waterfall across services with `openinference.span.kind` pills, plus links to **Jaeger UI** (http://localhost:16686) and **Arize Phoenix** (http://localhost:6006).
   - **Trajectory Eval & Resilience:** Automated `5/5` invariant scorecard and `P0` queue preemption view.
   - **LangGraph Pipeline (Mermaid):** Live topology exported from `StateGraph.get_graph(xray=True).draw_mermaid()`, plus instructions for **LangGraph Studio** (`langgraph dev`).

---

## Optional: Switch from Demo Mode (`mock`) to a Real LLM

By default, `.env` sets `LLM_PROVIDER=mock`. To connect a real AI model:

1. **Google Gemini (Free tier available):**
   - Get a free API key at https://aistudio.google.com/apikey.
   - Open `.env` and update:
     ```env
     LLM_PROVIDER=gemini
     GEMINI_API_KEY=paste-your-key-here
     FAST_MODEL=gemini-3.5-flash-lite
     REASONING_MODEL=gemini-3.5-flash
     ```
2. **OpenAI or Local Ollama:**
   - For OpenAI, set `LLM_PROVIDER=openai`, `OPENAI_API_KEY=...`, `FAST_MODEL=gpt-4o-mini`, `REASONING_MODEL=gpt-4o`.
   - For local Ollama, set `LLM_PROVIDER=openai`, `OPENAI_API_KEY=ollama`, `OPENAI_BASE_URL=http://localhost:11434/v1`, and your model names.
3. Restart your server (`Ctrl+C` then rerun `uvicorn ...`), or run `docker compose up -d --build`.

### Optional: Use Real Flight & Hotel Sandbox APIs (Zero Money Spent)

By default, flights and hotels use deterministic Istanbul fixtures so everything works offline with zero setup. To connect real travel APIs in free test/sandbox mode:
1. **Real Flights ([Duffel v2](https://duffel.com)):** Set `DUFFEL_API_KEY=duffel_test_...` in `.env`.
2. **Real Hotels ([LiteAPI v3.0](https://www.liteapi.travel)):** Set `LITEAPI_API_KEY=sand_...` in `.env`.
If a key is omitted or an external call fails, `flight-service` and `hotel-service` automatically fall back to the built-in Istanbul fixtures.

---

## 6 Hands-On Experiments to Try in the Dashboard

1. **Happy Path & Disruption Recovery (`+$15 -> $595`):** Run with default `$600` cap -> Approve Quote v1 (`$580`) -> Trigger Return Flight Cancellation -> Observe P0 Priority Queue preemption, hotel `HTL-SULTAN-01` preservation, and A2A replacement (`$595 <= $600`).
2. **Budget Shortfall & Raising Cap (`+$25 -> $605`):** Switch disruption preset to `+$25 net -> $605` -> Approve v1 -> Trigger Cancellation -> Observe `Shortfall Ask` HITL pause -> Raise cap to `$605` -> Approve v2.
3. **Fault Containment & Retry/Fallback:** Set Flight Fault Mode to `Persistent 503` and check `Simulate Weather 503` -> Observe Backup GDS fallback (`IST-TK206-FB`, `$268`) while weather failure is isolated cleanly without crashing the trip.
4. **Atomic Compensating Rollback:** Check `Simulate Hotel Hold 500` -> Observe the flight hold being placed and immediately rolled back when the hotel hold fails (zero partial bookings).
5. **Distributed Tracing in Jaeger & Redis Cache Hit:** Run the same search twice in Docker Compose, then open http://localhost:16686 (`service=coordinator`) to compare the first run (HTTP spans across 4 containers) with the second run (`cache.hit=true`).
6. **Guardrails & Idempotency:** Select `Restricted: export_traveler_pii` to see the Input Guardrail block before any ledger write, or click `Test Stale v1 Approval` after editing a quote (`409` blocked).

---

## Repository Map — Every Folder Explained

Every folder in this project has its own beginner-friendly `README.md` explaining what it is, why it exists, and what every file inside does:

| Folder | Beginner Guide | What Lives Here (Plain English) |
| --- | --- | --- |
| [`coordinator/`](coordinator/README.md) | [coordinator/README.md](coordinator/README.md) | **"The Brain"** — LangGraph workflow, FastAPI server, LLM router, guardrails, Redis cache, and resilience helpers. |
| [`coordinator/static/`](coordinator/static/README.md) | [coordinator/static/README.md](coordinator/static/README.md) | Single-file Mission Control Web Dashboard (`index.html`, zero npm/build step). |
| [`services/`](services/README.md) | [services/README.md](services/README.md) | **"The Hands"** — Overview of the 3 isolated microservices and `local` vs `http` modes. |
| [`services/flight_service/`](services/flight_service/README.md) | [services/flight_service/README.md](services/flight_service/README.md) | Isolated Flight & A2A Rebooking service (`:8001`) with live Inspector UI. |
| [`services/hotel_service/`](services/hotel_service/README.md) | [services/hotel_service/README.md](services/hotel_service/README.md) | Isolated Hotel & Atomic Rollback service (`:8002`) with live Inspector UI. |
| [`services/guide_weather_service/`](services/guide_weather_service/README.md) | [services/guide_weather_service/README.md](services/guide_weather_service/README.md) | Isolated Weather, FX, TF-IDF Policy RAG & MCP Workspace service (`:8003`) with live Playground UI. |
| [`shared/`](shared/README.md) | [shared/README.md](shared/README.md) | Pydantic v2 contracts (`schemas.py`), Jaeger/Phoenix OpenTelemetry plumbing (`telemetry.py`), and Inspector UI shell (`service_ui.py`). |
| [`data/`](data/README.md) | [data/README.md](data/README.md) | Local runtime SQLite checkpoints & MCP JSON outputs (safe to delete) plus `policies/`. |
| [`data/policies/`](data/policies/README.md) | [data/policies/README.md](data/policies/README.md) | Grounded Markdown travel policies searched by the RAG retriever (`POL-BAG-2025` vs `POL-BAG-2026`, `POL-MUSEUM-2026`, etc.). |
| [`scripts/`](scripts/README.md) | [scripts/README.md](scripts/README.md) | Terminal runner (`demo_cli.py`) to test all 5 scenarios without opening a browser. |
| [`tests/`](tests/README.md) | [tests/README.md](tests/README.md) | Automated `pytest` suite covering all workflow branches, the 5 pillars, and all UIs. |
| [`docs/`](docs/README.md) | [docs/README.md](docs/README.md) | Step-by-step Chapter 3 educational guides explaining every production engineering pattern. |

---

## Troubleshooting for Beginners

- **Port `8000` is already in use:** Stop whatever is using port `8000`, OR run on port `8010`:
  - Docker: `COORDINATOR_PORT=8010 docker compose up -d --build` (then open http://localhost:8010)
  - Local Python: `uvicorn coordinator.main:app --reload --port 8010`
- **Docker says "Cannot connect to the Docker daemon":** Open the **Docker Desktop** app and wait until its status says "Running", then re-run `docker compose up -d --build`.
- **Windows says `python3` not found:** Use `python` instead of `python3` (e.g., `python -m venv .venv`).
- **Windows PowerShell blocks `Activate.ps1`:** Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then re-run `.\.venv\Scripts\Activate.ps1`.
- **Changes to `.env` did not apply:** Restart `uvicorn` (`Ctrl+C` and start again) or run `docker compose up -d` so containers reload `.env`.
- **Running offline (no internet):** Live weather (Open-Meteo) and FX (Frankfurter) automatically fall back to built-in Istanbul fixtures after a 3-second timeout—no errors!

---

## Educational Documentation (`docs/`)

Every module in the codebase links directly to its companion guide in [`docs/`](docs/README.md):

| Guide | Topic & Chapter 3 Pillar | Key Code Files |
| --- | --- | --- |
| [Learning Hub](docs/README.md) | Reading order & curated external resources | — |
| [01 · Observability](docs/01-observability.md) | OpenTelemetry spans, Jaeger & Arize Phoenix UI, & 5-invariant Trajectory Eval | [`shared/telemetry.py`](shared/telemetry.py), [`coordinator/evaluator.py`](coordinator/evaluator.py) |
| [02 · Explainability](docs/02-explainability.md) | Auditable ReAct trails & TF-IDF RAG conflict resolution | [`services/guide_weather_service/rag.py`](services/guide_weather_service/rag.py) |
| [03 · Isolation & Protocols](docs/03-isolation-docker.md) | Dockerfiles, non-root containers, MCP JSON-RPC & A2A | [`docker-compose.yml`](docker-compose.yml), [`coordinator/service_clients.py`](coordinator/service_clients.py) |
| [04 · Scalability](docs/04-scalability.md) | Async fan-out, Redis cache, Context Pruning & Model Routing | [`coordinator/llm_router.py`](coordinator/llm_router.py), [`coordinator/cache_store.py`](coordinator/cache_store.py) |
| [05 · Fault Tolerance](docs/05-fault-tolerance.md) | Pydantic contracts, retries, rollback, guardrails & idempotency | [`shared/schemas.py`](shared/schemas.py), [`coordinator/resilience.py`](coordinator/resilience.py), [`coordinator/guardrails.py`](coordinator/guardrails.py) |
| [06 · LangGraph Walkthrough](docs/06-langgraph-walkthrough.md) | State reducers, parallel fan-out/in & HITL `interrupt()` | [`coordinator/state.py`](coordinator/state.py), [`coordinator/graph.py`](coordinator/graph.py) |
