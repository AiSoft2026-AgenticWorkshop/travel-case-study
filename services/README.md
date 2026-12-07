# `services/` — "The Hands" (Isolated Microservices)

## 1. What Is This Folder?
If [`coordinator/`](../coordinator/README.md) is the **Brain** making decisions, `services/` is the **Hands** doing the specialized real-world jobs:
- Booking and holding flights (plus talking to an airline rebooking agent)
- Booking and holding hotel rooms
- Checking weather, converting currencies, searching policy documents, and saving your trip to a calendar

Each job lives in its own separate subfolder and runs as its own independent mini web server.

---

## 2. Why Are They Separate? (**Pillar 3: Container Isolation**)
Imagine putting an airline booking system, a hotel reservation system, and a weather scraper into one giant Python file:
- If the weather scraper crashes or runs out of memory, it takes down flight bookings too.
- A rogue prompt or bug in one tool could accidentally read or overwrite another service's private data.

By splitting them into **3 isolated microservices**:
- Each service runs in its own Docker container with its own memory limit (`256m`), its own private RAM (`_HOLDS`, `_OPERATIONS`), and its own **live Web Inspector UI** so you can watch its internal state change during a demo!
- Best of all, beginners don't *have* to use Docker to run them: when `SERVICE_MODE=local`, the Coordinator talks to these exact same FastAPI apps directly in Python memory (`httpx.ASGITransport`), with zero code duplication.

---

## 3. What Every Subfolder & File Does

| Item | Port | Plain-English Purpose |
|---|---|---|
| [`flight_service/`](flight_service/README.md) | `:8001` | Searches flights, simulates `503` airline outages, creates/confirms/releases flight holds idempotently, and acts as an **A2A (Agent-to-Agent)** airline rebooking peer (`/.well-known/agent.json`, `/a2a/tasks`). |
| [`hotel_service/`](hotel_service/README.md) | `:8002` | Searches Istanbul hotels, simulates a sold-out primary hotel fallback, creates/confirms/releases hotel holds, and can simulate an HTTP `500` crash to demonstrate **atomic rollback**. |
| [`guide_weather_service/`](guide_weather_service/README.md) | `:8003` | Fetches live weather (Open-Meteo) and currency rates (Frankfurter) with safe fallbacks, runs **TF-IDF Policy RAG** over `data/policies/`, and hosts an **MCP (Model Context Protocol)** JSON-RPC server (`/mcp`) to save calendar events. |
| [`__init__.py`](__init__.py) | — | Marks `services/` as a Python package. |

---

## 4. How It Connects to the Rest of the App
- Called exclusively by [`coordinator/service_clients.py`](../coordinator/service_clients.py).
- Every service imports shared data models (`FlightOption`, `HotelOption`, `WeatherSummary`), OpenTelemetry tracing, and the Inspector UI shell from [`shared/`](../shared/README.md).

---

## 5. Try It Yourself
When running Docker Compose (`docker compose up -d`), open all 3 service UIs side by side:
- Flight & A2A Inspector: **http://localhost:8001**
- Hotel & Rollback Inspector: **http://localhost:8002**
- Guide, Policy RAG & MCP Explorer: **http://localhost:8003**
