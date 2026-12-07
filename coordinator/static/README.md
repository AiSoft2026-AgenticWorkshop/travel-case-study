# `coordinator/static/` — The Mission Control Web Dashboard

## 1. What Is This Folder?
This folder holds the **browser user interface** you see when you open `http://localhost:8000`. It lets you click buttons to launch trips, inject simulated failures (`503` outages, sold-out hotels, `+$25` disruptions), answer Human-in-the-Loop (HITL) approval prompts, and watch the workflow graph light up in real time.

---

## 2. Why Is It Just One HTML File?
Many modern web apps require installing Node.js, `npm`, React, Vite, and hundreds of megabytes of JavaScript packages just to show a page.

We intentionally kept the entire dashboard in **one plain HTML + CSS + JavaScript file** (`index.html`) with **zero build step** so beginners can:
- Open `index.html`, read how the browser talks to FastAPI (`fetch('/api/runs')` and `EventSource('/api/runs/.../stream')`), change a color or label, and simply hit **Refresh** in the browser!
- Run the entire project with only Python or Docker—no Node.js toolchain needed.

---

## 3. What Every File Inside Does

| File | Plain-English Purpose |
|---|---|
| [`index.html`](index.html) | **Single-File Dashboard:** Contains the top Mission Control Dock (links to `:8001`, `:8002`, `:8003`, Redis UI, Jaeger, Arize Phoenix, and LangGraph Studio), scenario controls, live Server-Sent Events (SSE) log, interactive SVG workflow graph, HITL approval buttons, and 5 inspection tabs (Itinerary/Ledger, ReAct/RAG Explainability, Jaeger/Phoenix Spans, Trajectory Eval, and Compiled LangGraph Mermaid view). |

---

## 4. How It Connects to the Rest of the App
- Served directly by [`coordinator/main.py`](../main.py) at `GET /`.
- Talks to these JSON/SSE endpoints on the Coordinator:
  - `GET /api/health` — Loads LLM mode, cache backend, and links to all other UIs.
  - `POST /api/runs` — Starts a new trip.
  - `POST /api/runs/{run_id}/resume` — Sends your HITL approval, edit, rejection, or disruption decision.
  - `GET /api/runs/{run_id}/stream` — Streams live node updates (`node_active`) over Server-Sent Events (SSE).
  - `GET /api/graph/mermaid` — Fetches the compiled LangGraph diagram.

---

## 5. Try It Yourself
1. Start the app (`docker compose up -d` or `uvicorn coordinator.main:app --port 8000`).
2. Open **http://localhost:8000** in your browser.
3. Click **Run Case Study**, then switch through the 5 tabs at the bottom to inspect every Production Pillar visually.
