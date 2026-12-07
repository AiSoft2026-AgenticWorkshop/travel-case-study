# `shared/` — Common Contracts, Tracing & Service UI Shell

## 1. What Is This Folder?
Even when microservices run in separate containers, they still need to **speak the exact same language** and **report traces into the same timeline**.

Think of `shared/` as the **shared rulebook and toolbox** copied into all 4 Docker containers (`coordinator`, `flight-service`, `hotel-service`, `guide-weather-service`). It contains zero business logic—only shared data formats, tracing plumbing, and the HTML template for the service inspector pages.

---

## 2. Why Does It Exist?
- **"Contracts Before Prompts" (Pillar 5):** When the Coordinator receives JSON from `flight-service` or asks an LLM for a `TripBrief`, Pydantic v2 models in `schemas.py` validate every field (types, positive prices, valid dates) before anything proceeds.
- **Distributed Tracing (Pillar 1):** `telemetry.py` wires OpenTelemetry so an HTTP call from `coordinator` to `hotel-service` carries a `traceparent` header, stitching all 4 containers into one waterfall in **Jaeger** and **Arize Phoenix**.

---

## 3. What Every File Inside Does

| File | Plain-English Purpose |
|---|---|
| [`schemas.py`](schemas.py) | **Strict Data Contracts (Pydantic v2):** Defines `RunTripRequest`, `TripBrief`, `FlightOption`, `HotelOption`, `WeatherSummary`, `PolicyCitation`, `Quote`, `BookingLedger`, `ReActStep`, `ExecutionEvent`, and `TrajectoryEvaluation`. |
| [`telemetry.py`](telemetry.py) | **OpenTelemetry + OpenInference Plumbing:** Configures `TracerProvider` with `_IgnoreProbesSampler` (filtering noisy `/health` and `/inspector` probes), exports spans to both **Jaeger** (`OTEL_EXPORTER_OTLP_ENDPOINT`) and **Arize Phoenix** (`PHOENIX_COLLECTOR_ENDPOINT`), captures spans in-memory (`InMemorySpanRecorder`), and suppresses noisy probe access logs. |
| [`__init__.py`](__init__.py) | Marks `shared/` as a Python package. |

---

## 4. How It Connects to the Rest of the App
- Every `Dockerfile` (`coordinator/Dockerfile`, `services/*/Dockerfile`) runs `COPY shared ./shared`.
- Changing a schema in `schemas.py` immediately protects both the Coordinator and the microservices at once.

---

## 5. Try It Yourself
Inspect the Pydantic schemas or test the OTLP endpoint parser directly in Python:
```bash
.venv/bin/python -c "from shared.schemas import TripBrief; print(list(TripBrief.model_fields))"
```
