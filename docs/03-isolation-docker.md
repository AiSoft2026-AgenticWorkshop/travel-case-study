# 03 · Container Isolation, MCP & A2A Protocols (Pillar 3)

**Code files:** [`docker-compose.yml`](../docker-compose.yml) · [`coordinator/Dockerfile`](../coordinator/Dockerfile) · [`coordinator/service_clients.py`](../coordinator/service_clients.py)

## 1. Separating the "Brain" from the "Hands"
Running tools directly inside the same process/OS as the orchestrator means a bug, memory leak, or malicious payload in one tool can crash or compromise the entire app.

In this project, `docker-compose.yml` separates responsibilities into **9 isolated containers** on a private `travel-net` bridge network—and every Python service exposes interactive OpenAPI **Swagger UI at `/docs`** (plus `/inspector` JSON):
- **`coordinator` (The Brain, `:8000`)** — Runs LangGraph, budget/guardrail logic, and the Travel AI Chatbot UI. Does *not* hold flight/hotel inventory directly.
- **`flight-service` (Hands, `:8001`)** — Owns flight search (Duffel v2 or fixtures), holds, confirmations, fault injection, and the **A2A** rebooking agent (`http://localhost:8001/docs`).
- **`hotel-service` (Hands, `:8002`)** — Owns hotel inventory (LiteAPI v3.0 or fixtures), holds, and simulated 500 rollback hook (`http://localhost:8002/docs`).
- **`guide-weather-service` (Hands, `:8003`)** — Owns Open-Meteo/Frankfurter adapters, RAG policy search, and the **MCP** JSON-RPC workspace server (`http://localhost:8003/docs`).
- **`redis` (`:6379`) + `redis-ui` (`:8081`)** — Shared response cache, P0 priority preemption queue, and Redis Commander browser UI (`http://localhost:8081`).
- **`dozzle` (`:8082`)** — Live streaming container logs across all services (`http://localhost:8082`).
- **`jaeger` (`:16686`, `:4318`)** — Distributed trace collector & HTTP waterfall UI (`http://localhost:16686`).
- **`phoenix` (`:6006`, `:4317`)** — Arize Phoenix AI/LLM/RAG OpenInference trace UI (`http://localhost:6006`).

## 2. Anatomy of Our Beginner-Friendly `Dockerfile`
Every Python service uses a ~16-line `Dockerfile`. Here is what each line does:
```dockerfile
FROM python:3.12-slim          # Minimal official Python image
WORKDIR /app                   # Working directory inside container
COPY requirements.txt .        # Copy dependencies first so Docker caches layers
RUN pip install --no-cache-dir -r requirements.txt
COPY shared ./shared           # Copy shared Pydantic contracts & OTel helpers
COPY services/flight_service ./services/flight_service
RUN adduser --disabled-password --gecos "" appuser && chown -R appuser:appuser /app
USER appuser                   # Security best practice: never run app code as root!
CMD ["uvicorn", "services.flight_service.main:app", "--host", "0.0.0.0", "--port", "8001"]
```
In `docker-compose.yml`, each service also sets `mem_limit: 256m` (or `512m` for `coordinator`) and a `healthcheck` so Docker restarts unhealthy services and waits for dependencies before starting `coordinator`.

## 3. Local Mode vs. Container Mode (`SERVICE_MODE`)
Beginners shouldn't need Docker just to run `pytest`. Look at [`coordinator/service_clients.py`](../coordinator/service_clients.py):
- When `SERVICE_MODE=http` (Docker Compose), `httpx.AsyncClient` sends real HTTP requests to `http://flight-service:8001`, etc.
- When `SERVICE_MODE=local`, `httpx.AsyncClient(transport=httpx.ASGITransport(app=...))` sends the exact same HTTP payloads directly to the FastAPI apps in memory—zero duplicated logic!

## 4. Open Protocols: MCP vs. A2A
Chapter 3 (Slide 16) highlights: *"Separate internal wiring from open protocols: use shared `TripState` internally, MCP for workspace tools, and A2A for opaque external agents."*

- **MCP (Model Context Protocol, JSON-RPC 2.0)** in `guide_weather_service/main.py`:
  1. `POST /mcp` with `method="tools/list"` discovers available workspace tools (`calendar.create_event`, `workspace.save_dossier`).
  2. `POST /mcp` with `method="tools/call"` writes confirmed trip dates to `data/calendar_events.json`.
- **A2A (Agent-to-Agent)** in `flight_service/main.py`:
  1. `GET /.well-known/agent.json` discovers the **Anatolia Sky Rebooking Agent** card and its `skills`.
  2. `POST /a2a/tasks` delegates a disruption replacement task and returns a signed replacement flight artifact (`IST-TK208-R` or `IST-TK212-R`).
