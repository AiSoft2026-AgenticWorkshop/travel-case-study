# `coordinator/` — The "Brain" (Orchestrator & Safety Rules)

## 1. What Is This Folder?
Think of a busy travel agency:
- The **travel coordinator** sits at the central desk. They don't fly airplanes or clean hotel rooms themselves—instead, they talk to the traveler, check the budget, call the airline and hotel desks in parallel, pause to ask for your approval before charging your card, and handle emergencies if a flight gets cancelled.

This `coordinator/` folder is that **central desk ("The Brain")**. It runs the AI agent workflow, enforces every safety guardrail, remembers where each trip is paused, and serves the Travel AI Concierge Chatbot UI.

---

## 2. Why Is It Separate?
In production AI engineering (**Pillar 3: Container Isolation**), you should never mix orchestration logic with external tool execution in the same container. Keeping `coordinator/` separate from [`services/`](../services/README.md) means:
- A crash or bug in a third-party weather API or hotel booking adapter cannot corrupt the coordinator's state.
- The coordinator never holds flight or hotel inventory in its own memory—it communicates with the services over HTTP APIs (or in-memory HTTP simulation in local mode).

---

## 3. What Every File Inside Does

| File / Subfolder | Plain-English Purpose |
|---|---|
| [`main.py`](main.py) | **Web Server & API:** Starts the FastAPI web app on port `8000`, serves the dashboard, runs trips (`POST /api/runs`), resumes paused approvals (`POST /api/runs/{id}/resume`), streams live updates (SSE), and exports the compiled LangGraph diagram (`/api/graph/mermaid`). |
| [`graph.py`](graph.py) | **The Workflow Map (LangGraph):** Defines every step ("node") of the trip—intake, routing, parallel flight/hotel/guide searches, budget critic, atomic holds, human approval pauses (`interrupt()`), booking confirmation, and post-booking disruption recovery. |
| [`state.py`](state.py) | **Shared Notebook (`TripState`):** Defines the dictionary of data passed from step to step inside LangGraph, including special "reducer" lists (`operator.add`) so parallel searches don't overwrite each other. |
| [`studio.py`](studio.py) | **LangGraph Studio Entrypoint:** Exposes the compiled graph without a custom database checkpointer so you can inspect and time-travel checkpoints visually using `langgraph dev` (port `2024`). |
| [`config.py`](config.py) | **Settings Loader:** Reads options from your `.env` file (such as `LLM_PROVIDER`, `SERVICE_MODE`, `REDIS_URL`, and UI URLs) using safe defaults. |
| [`llm_router.py`](llm_router.py) | **Smart AI Model Router & Context Pruner:** Sends simple tasks (routing/extraction) to a fast, cheap model (`fast` tier) and complex tasks (budget auditing/itinerary synthesis) to a stronger model (`reasoning` tier), while trimming old chat history (`prune_context`) so prompts don't overflow. Works with `mock` (zero API keys), `gemini`, or `openai`. |
| [`cache_store.py`](cache_store.py) | **Speed & Priority Queue (Redis):** Caches flight/hotel searches so repeat runs are instant, and runs a `P0` priority queue so an emergency flight cancellation jumps ahead of normal tasks. Falls back to in-memory Python dicts if Redis is not running. |
| [`resilience.py`](resilience.py) | **Self-Healing & Rollback:** Automatically retries temporary `503` errors with jittered delays, trips a circuit breaker if a provider is down, and executes **atomic rollback** (if the hotel hold fails after the flight was held, it immediately releases the flight hold). |
| [`guardrails.py`](guardrails.py) | **Security & Privacy Checks:** Blocks unauthorized admin/PII export requests *before* the workflow runs, and scrubs any leaked emails, phone numbers, or credit card numbers *after* the AI writes the final itinerary. |
| [`evaluator.py`](evaluator.py) | **5-Invariant Trajectory Grader:** Automatically checks every finished booking against 5 strict math & logic rules (under budget, matching flight/hotel dates, no duplicate confirmations, hotel preserved during disruptions, and explainability/PII checks present). |
| [`service_clients.py`](service_clients.py) | **Phone Lines to the Services:** Calls `flight-service`, `hotel-service`, and `guide-weather-service` over real HTTP in Docker (`SERVICE_MODE=http`) or directly in Python RAM (`SERVICE_MODE=local`), while passing OpenTelemetry `traceparent` headers so traces connect across services. |
| [`Dockerfile`](Dockerfile) | **Container Blueprint:** Instructions for Docker to package the coordinator into an isolated, non-root Linux container. |
| [`__init__.py`](__init__.py) | Marks `coordinator/` as a Python package so files can import from `coordinator.*`. |
| [`static/`](static/README.md) | Holds the single-file Travel AI Concierge Chatbot UI (`index.html`). |

---

## 4. How It Connects to the Rest of the App
- Reads shared data contracts and tracing helpers from [`shared/`](../shared/README.md).
- Calls the three microservices inside [`services/`](../services/README.md).
- Saves checkpoints (so paused Human-in-the-Loop approvals survive restarts) into [`data/checkpoints.db`](../data/README.md).
- Sends traces to **Jaeger** (`:16686`) and **Arize Phoenix** (`:6006`), caches in **Redis** (`:6379`), and streams logs viewable in **Dozzle** (`:8082`).

---

## 5. Try It Yourself
Run just the Coordinator locally (from the project root, with `.venv` activated):
```bash
uvicorn coordinator.main:app --reload --port 8000
```
Then open **http://localhost:8000** in your browser.
