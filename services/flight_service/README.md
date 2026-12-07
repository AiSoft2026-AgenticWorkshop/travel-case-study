# `services/flight_service/` — Flight Inventory & A2A Rebooking Agent (`:8001`)

## 1. What Is This Folder?
This folder is a standalone **Flight Booking Microservice** running on port `8001`. It acts like an airline reservation desk that:
- Keeps its own private list of Istanbul flights and active seat holds (`_HOLDS`).
- Can intentionally fail with HTTP `503 Service Unavailable` errors so you can test retries and Backup GDS fallback (**Pillar 5: Fault Tolerance**).
- Publishes an **A2A (Agent-to-Agent)** Agent Card (`/.well-known/agent.json`) so when a confirmed return flight gets cancelled later, the Coordinator can ask an external airline peer agent for a replacement flight quote.

---

## 2. Why Does It Exist?
- **Isolation:** The Coordinator never touches `_HOLDS` directly—it must make HTTP requests (`POST /search`, `/hold`, `/confirm`, `/release`), just like a real external airline API.
- **Idempotency:** Every hold/confirm/release request includes a unique `operation_id`. If a network glitch causes the Coordinator to send the same `confirm` twice, `_OPERATIONS` returns the saved receipt without double-charging!
- **A2A Protocol Demo:** Shows how an external agent advertises its skills (`quote_replacement`) via a standard JSON card instead of sharing internal Python code.

---

## 3. What Every File Inside Does

| File | Plain-English Purpose |
|---|---|
| [`main.py`](main.py) | **FastAPI Server & Inspector UI:** Implements `POST /search`, `/hold`, `/confirm`, `/release`, `GET /.well-known/agent.json`, `POST /a2a/tasks`, `GET /inspector` (JSON state), and `GET /` (live HTML Inspector UI). |
| [`providers.py`](providers.py) | **Optional Duffel v2 Adapter:** Searches real flights, creates hold orders (`type="hold"`), fulfills payments, and cancels holds when `DUFFEL_API_KEY` is set—automatically falling back to Istanbul fixtures when blank or on error. |
| [`Dockerfile`](Dockerfile) | **Container Blueprint:** Builds the isolated non-root `flight-service` Docker container exposing port `8001`. |
| [`__init__.py`](__init__.py) | Marks `services.flight_service` as a Python package. |

---

## 4. How It Connects to the Rest of the App
- Called by [`coordinator/service_clients.py`](../../coordinator/service_clients.py) during parallel search, atomic hold/confirm/release, and post-booking disruption replanning.
- Shares [`shared/schemas.py`](../../shared/schemas.py), [`shared/telemetry.py`](../../shared/telemetry.py) (so Jaeger/Phoenix show `flight-service` spans), and [`shared/service_ui.py`](../../shared/service_ui.py).

---

## 5. Try It Yourself
- **With Docker Compose:** Open **http://localhost:8001** to see live holds, confirmed PNRs, 503 fault counts, and click **Test A2A** buttons directly.
- **Standalone without Docker:**
  ```bash
  uvicorn services.flight_service.main:app --reload --port 8001
  ```
  Then visit **http://localhost:8001** (UI) or **http://localhost:8001/docs** (interactive Swagger API docs).
- **Using Real Sandbox APIs (Optional):** Create a free account at [Duffel](https://duffel.com), copy a test token (`duffel_test_...`) into `DUFFEL_API_KEY` in `.env`, and restart—leave it blank to use deterministic Istanbul fixtures automatically.
