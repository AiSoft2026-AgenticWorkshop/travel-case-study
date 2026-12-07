# `services/hotel_service/` — Hotel Inventory & Atomic Rollback (`:8002`)

## 1. What Is This Folder?
This folder is a standalone **Hotel Reservation Microservice** running on port `8002`. It manages three simulated Istanbul hotels (`Sultanahmet Courtyard Inn`, `Karakoy Harbor Loft`, and `Galata Terrace Suites`) and their room holds.

It also includes two special workshop test switches:
1. **`sold_out_primary=true`:** Marks the `$240` Sultanahmet hotel as sold out so the agent automatically picks the `$250` Karakoy fallback.
2. **`simulate_hold_failure=true`:** Pretends the hotel system crashed with an HTTP `500` error right after the flight was held—proving **atomic compensating rollback**!

---

## 2. Why Does It Exist?
Imagine booking a trip where your flight gets reserved (`FLT-HOLD`), and 1 second later the hotel reservation crashes (`500`). Without a rollback rule, you'd be stuck paying for a flight with nowhere to sleep!

Keeping `hotel-service` isolated lets students see two separate containers coordinate safely: when `hotel-service:8002` returns `500`, the Coordinator immediately calls `/release` on `flight-service:8001` so **neither** booking is left dangling.

---

## 3. What Every File Inside Does

| File | Plain-English Purpose |
|---|---|
| [`main.py`](main.py) | **FastAPI Server & Rollback Monitor UI:** Implements `POST /search`, `/hold`, `/confirm`, `/release`, `GET /inspector` (JSON state), and `GET /` (live HTML Inspector UI showing holds, vouchers, and simulated 500 rollbacks). |
| [`providers.py`](providers.py) | **Optional LiteAPI v3.0 Adapter:** Searches real hotel rates, prebooks (`POST /rates/prebook`), books (`POST /rates/book`), and cancels (`PUT /bookings/{id}`) when `LITEAPI_API_KEY` is set—automatically falling back to Istanbul fixtures when blank or on error. |
| [`Dockerfile`](Dockerfile) | **Container Blueprint:** Builds the isolated non-root `hotel-service` Docker container exposing port `8002`. |
| [`__init__.py`](__init__.py) | Marks `services.hotel_service` as a Python package. |

---

## 4. How It Connects to the Rest of the App
- Called by [`coordinator/service_clients.py`](../../coordinator/service_clients.py) and [`coordinator/resilience.py`](../../coordinator/resilience.py) (`atomic_place_holds`).
- During a post-booking flight cancellation, the Coordinator verifies and **preserves** the confirmed hotel voucher here rather than cancelling your room.

---

## 5. Try It Yourself
- **With Docker Compose:** Open **http://localhost:8002**. Then on the Coordinator (`:8000`), check **"Simulate Hotel Hold 500 (Atomic Rollback)"** and click **Run Case Study**—watch `hotel-service` record the `500` failure while `flight-service` (`:8001`) flips its hold to `released`.
- **Standalone without Docker:**
  ```bash
  uvicorn services.hotel_service.main:app --reload --port 8002
  ```
  Then visit **http://localhost:8002** or **http://localhost:8002/docs**.
- **Using Real Sandbox APIs (Optional):** Sign up for a free sandbox key (`sand_...`) at [LiteAPI / Nuitée](https://www.liteapi.travel), set `LITEAPI_API_KEY` in `.env`, and restart—leave it blank to use deterministic Istanbul fixtures automatically.
