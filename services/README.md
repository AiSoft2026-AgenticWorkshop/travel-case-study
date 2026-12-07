# `services/` — "The Hands" (Isolated Microservices)

## 1. What Is This Folder?
If [`coordinator/`](../coordinator/README.md) is the **Brain** making decisions, `services/` is the **Hands** doing the specialized real-world jobs:
- Searching & holding flights (Duffel v2 or fixtures) + A2A airline rebooking
- Searching & holding hotel rooms (LiteAPI v3.0 or fixtures) + rollback hook
- Checking weather, converting currencies, searching policy documents (RAG), and running an MCP workspace server

Each job lives in its own separate subfolder and runs as its own independent FastAPI microservice with interactive **OpenAPI / Swagger UI at `/docs`**.

---

## 2. Why Are They Separate? (**Pillar 3: Container Isolation**)
- If one external API crashes or hangs, it cannot corrupt the coordinator's state or crash the other services.
- Each service runs in its own Docker container with its own memory limit (`256m`), its own private RAM (`_HOLDS`, `_OPERATIONS`), and emits live structured logs viewable in **Dozzle (`:8082`)** plus distributed OpenTelemetry spans viewable in **Jaeger (`:16686`)** and **Arize Phoenix (`:6006`)**.
- When `SERVICE_MODE=local`, the Coordinator talks to these exact same FastAPI apps directly in Python memory (`httpx.ASGITransport`), with zero code duplication.

---

## 3. What Every Subfolder & File Does

| Item | Port | Plain-English Purpose |
|---|---|---|
| [`flight_service/`](flight_service/README.md) | `:8001` | Searches flights (Duffel v2 or fixtures), simulates `503` outages, manages idempotent holds, and exposes an **A2A** rebooking peer (`/.well-known/agent.json`, `/a2a/tasks`). |
| [`hotel_service/`](hotel_service/README.md) | `:8002` | Searches Istanbul hotels (LiteAPI v3.0 or fixtures), simulates a sold-out primary hotel fallback, manages idempotent holds, and supports an HTTP `500` hook for **atomic rollback**. |
| [`guide_weather_service/`](guide_weather_service/README.md) | `:8003` | Fetches live weather (Open-Meteo) and FX rates (Frankfurter) with fallbacks, runs **TF-IDF Policy RAG** over `data/policies/`, and hosts an **MCP** JSON-RPC server (`/mcp`). |
| [`__init__.py`](__init__.py) | — | Marks `services/` as a Python package. |

---

## 4. How It Connects to the Rest of the App
- Called exclusively by [`coordinator/service_clients.py`](../coordinator/service_clients.py).
- Shares Pydantic v2 contracts and OpenTelemetry tracing from [`shared/`](../shared/README.md).

---

## 5. Try It Yourself
Inspect any microservice using real industry tools:
- **Interactive Swagger API Docs:** `http://localhost:8001/docs`, `http://localhost:8002/docs`, `http://localhost:8003/docs` (each `GET /` redirects to `/docs`)
- **Live Container Activity Logs:** **Dozzle** at `http://localhost:8082`
- **Distributed & AI Traces:** **Jaeger** (`:16686`) and **Arize Phoenix** (`:6006`)
