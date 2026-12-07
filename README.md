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
3. **Isolation:** 9-container **Docker Compose** architecture separating the orchestration "Brain" (`coordinator`) from isolated "Hands" (`flight-service` + A2A, `hotel-service`, `guide-weather-service` + RAG + MCP), plus `redis`, `redis-ui`, `dozzle`, `jaeger`, and `phoenix`. Each service exposes interactive OpenAPI **Swagger `/docs`**. Also runs locally without Docker via `SERVICE_MODE=local`.
4. **Scalability:** Async FastAPI + **LangGraph** parallel fan-out + persistent SQLite checkpointing (`AsyncSqliteSaver`) + **Redis** caching & P0 preemption queue + **Context Pruning** + **Smart Model Routing** (Fast tier vs Reasoning tier).
5. **Fault Tolerance & Guardrails:** Strict Pydantic v2 contracts ("Contracts Before Prompts"), bounded retries, Backup GDS fallback (`IST-TK206-FB`), Weather Fault Containment Barrier, atomic hold with compensating rollback, idempotent confirmations, stale quote-version protection, PII scrubbing, and HITL interrupts.

---

## Step-by-Step Setup for Beginners

### Step 0: Prerequisites (Choose One Path)

You only need **Path A** (Docker Desktop — easiest, includes Jaeger, Arize Phoenix, Dozzle & Redis UI) **OR** **Path B** (Python — no Docker required).

| Tool | Required For | Check If Installed | Download Link |
| --- | --- | --- | --- |
| **Git** *(optional)* | Downloading the code | `git --version` | https://git-scm.com/downloads |
| **Docker Desktop** | **Path A** (Full 9-container stack) | `docker --version` | https://www.docker.com/products/docker-desktop/ |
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

#### Path A — Full 9-Container Stack with Docker Compose (Recommended)

This starts the **Travel AI Chatbot**, the 3 isolated microservice APIs (with Swagger `/docs`), plus **LangGraph Studio**, **Arize Phoenix**, **Jaeger**, **Dozzle Live Logs**, and **Redis Commander**.

1. Make sure **Docker Desktop** is open and running.
2. Start everything:
   ```bash
   docker compose up -d --build
   ```
   *(The first build takes ~2–4 minutes while downloading Python, Redis, Jaeger, Dozzle, and Phoenix images. Subsequent starts take a few seconds.)*
3. Check that all 9 containers are running:
   ```bash
   docker compose ps
   ```
4. Open the **Real-World Tools & UIs** in your browser:

| Tool / UI | URL | What You Inspect & Control |
|---|---|---|
| **Travel AI Chatbot ("Brain")** | http://localhost:8000 | Clean chat interface with inline Quote/Hold cards, HITL approvals, disruption simulation & **⚙ Fault Lab** |
| **LangGraph Studio *(optional)*** | http://127.0.0.1:2024 | Real LangGraph visual graph, state inspector & checkpoint time-travel (`pip install -e ".[studio]" && langgraph dev`) |
| **Arize Phoenix (LLM/RAG Traces)** | http://localhost:6006 | OpenInference prompts/outputs, `gemini-3.5-flash-lite` vs `flash` routing, RAG documents, tool calls |
| **Jaeger (Distributed Waterfall)** | http://localhost:16686 | Cross-container HTTP waterfall via W3C `traceparent` |
| **Dozzle (Live Container Logs)** | http://localhost:8082 | Real-time streaming logs across all containers (holds, Duffel PNRs, rollbacks, A2A, MCP) |
| **Redis Commander** | http://localhost:8081 | Live `cache:*` keys with TTL countdowns and `queue:p0` preemption entries |
| **Swagger API Docs (Microservices)** | http://localhost:8001/docs · :8002/docs · :8003/docs | Standard OpenAPI / Swagger UI for Flight, Hotel, and Guide/RAG/MCP (`/inspector` JSON available there too) |
| **MCP Inspector *(optional)*** | `npx @modelcontextprotocol/inspector` | Official MCP client debugger against `http://localhost:8003/mcp` |
| **Duffel Dashboard *(optional)*** | https://app.duffel.com | View real sandbox flight orders, holds, and cancellations created with `DUFFEL_API_KEY` |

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

# Start the Travel AI Chatbot & API
uvicorn coordinator.main:app --reload --port 8000
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Start the Travel AI Chatbot & API
uvicorn coordinator.main:app --reload --port 8000
```

Then open http://localhost:8000 in your browser!

**Want to run in your terminal without a browser, or run the automated tests?** (With `.venv` activated):
```bash
# Run the beginner terminal walkthrough
python scripts/demo_cli.py --scenario disruption-25

# Or run standalone live API code examples directly (Gemini, Duffel, Weather/FX, RAG/MCP)
python scripts/live_examples/03_weather_and_fx_live.py --phoenix

# Run all automated tests
pytest -v tests/
```

---

## Your First 3-Minute Walkthrough

Once http://localhost:8000 is open:

1. Click the **3-Day Istanbul Trip ($600)** starter prompt (or type your own request) and press **Send**.
2. Notice the assistant returns an inline **Quote & Hold Card** (`$580 <= $600` cap, `$20` margin) and pauses for approval.
3. Click **Approve & Book** -> a receipt (`RCPT-...`) is issued and synced via MCP to `data/calendar_events.json`.
4. Click **Simulate Return Flight Cancellation** -> watch `Replan Flight` preserve hotel `HTL-SULTAN-01`, preempt the `P0` queue, and rebook via A2A (`$595`).
5. Click **Approve & Book**, then **End Trip Cleanly**.
6. Click **Arize Phoenix ↗**, **Jaeger Trace ↗**, or **Live Logs ↗** under any assistant message (or open **Real Tools ▾** in the header) to inspect the real LLM prompts/outputs, RAG citations, distributed waterfall, and live container logs. (Open **⚙ Fault Lab** next to the chat input to trigger `503` outages, sold-out hotels, atomic `500` rollbacks, or guardrail blocks.)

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

## 6 Hands-On Experiments to Try in the Chatbot & Real Tools

1. **Happy Path & Disruption Recovery (`+$15 -> $595`):** Send the default `$600` Istanbul prompt -> Click **Approve & Book** -> Click **Simulate Return Flight Cancellation** -> Observe P0 Priority Queue preemption in **Redis Commander (`:8081`)**, hotel `HTL-SULTAN-01` preservation, and A2A replacement (`$595 <= $600`).
2. **Budget Shortfall & Raising Cap (`+$25 -> $605`):** Open **⚙ Fault Lab** next to the chat input, switch disruption preset to `+$25 net -> $605`, send prompt -> Click **Approve & Book** -> Click **Simulate Return Flight Cancellation** -> Observe the inline Budget Shortfall card -> Click **Raise Budget to $605** -> Click **Approve & Book**.
3. **Fault Containment & Retry/Fallback:** In **⚙ Fault Lab**, set Flight Fault Mode to `Persistent 503` and check `Weather 503 (Fault containment)` -> Observe Backup GDS fallback (`IST-TK206-FB`, `$268`) while weather failure is isolated cleanly without crashing the trip.
4. **Atomic Compensating Rollback:** In **⚙ Fault Lab**, check `Hotel Hold 500 (Atomic rollback)` -> Observe the flight hold being placed and immediately rolled back when the hotel hold fails (watch live logs in **Dozzle `:8082`**).
5. **Distributed Tracing, AI Spans & Redis Cache Hit:** Run the same prompt twice in Docker Compose, then click **Arize Phoenix ↗** (`:6006`) for LLM/RAG spans and **Jaeger Trace ↗** (`:16686`) to compare Run 1 (HTTP spans across 4 containers) with Run 2 (`cache.hit=true`).
6. **Guardrails & Idempotency:** In **⚙ Fault Lab**, select `Restricted: export_traveler_pii` to see the Input Guardrail block before any ledger write, or test stale quote version `409` blocking via `POST /api/runs/{run_id}/resume` in Swagger (`http://localhost:8000/docs`).

---

## Repository Map — Every Folder Explained

Every folder in this project has its own beginner-friendly `README.md` explaining what it is, why it exists, and what every file inside does:

| Folder | Beginner Guide | What Lives Here (Plain English) |
| --- | --- | --- |
| [`coordinator/`](coordinator/README.md) | [coordinator/README.md](coordinator/README.md) | **"The Brain"** — LangGraph workflow, FastAPI server, LLM router, guardrails, Redis cache, and resilience helpers. |
| [`coordinator/static/`](coordinator/static/README.md) | [coordinator/static/README.md](coordinator/static/README.md) | Single-file Travel AI Chatbot UI (`index.html`, zero npm/build step). |
| [`services/`](services/README.md) | [services/README.md](services/README.md) | **"The Hands"** — Overview of the 3 isolated microservices and `local` vs `http` modes. |
| [`services/flight_service/`](services/flight_service/README.md) | [services/flight_service/README.md](services/flight_service/README.md) | Isolated Flight & A2A Rebooking service (`:8001/docs`) with optional Duffel v2 integration. |
| [`services/hotel_service/`](services/hotel_service/README.md) | [services/hotel_service/README.md](services/hotel_service/README.md) | Isolated Hotel & Atomic Rollback service (`:8002/docs`) with optional LiteAPI v3.0 integration. |
| [`services/guide_weather_service/`](services/guide_weather_service/README.md) | [services/guide_weather_service/README.md](services/guide_weather_service/README.md) | Isolated Weather, FX, TF-IDF Policy RAG & MCP Workspace service (`:8003/docs`). |
| [`shared/`](shared/README.md) | [shared/README.md](shared/README.md) | Pydantic v2 contracts (`schemas.py`) and Jaeger/Phoenix OpenTelemetry plumbing (`telemetry.py`). |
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
