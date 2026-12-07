# `coordinator/static/` — Travel AI Concierge Chatbot UI

## 1. What Is This Folder?
This folder holds the **travel chatbot interface** you see when you open `http://localhost:8000`. It gives users a clean, conversational experience to plan trips, review inline Quote & Hold cards, answer Human-in-the-Loop (HITL) approval prompts, and simulate flight disruptions—while linking directly to real-world engineering tools (**LangGraph Studio**, **Arize Phoenix**, **Jaeger**, **Dozzle**, **Redis Commander**, **Swagger `/docs`**, and **Duffel**) from the top **Real Tools ▾** menu.

---

## 2. Why Is It Just One HTML File?
Instead of requiring Node.js, `npm`, React, or a frontend build step, the entire chat UI lives in one plain HTML + CSS + JavaScript file (`index.html`). Beginners can open it, read how the browser calls FastAPI (`fetch('/api/runs')` and `EventSource('/api/runs/.../stream')`), and refresh immediately after any edit.

---

## 3. What Every File Inside Does

| File | Plain-English Purpose |
|---|---|
| [`index.html`](index.html) | **Travel AI Chatbot UI:** Clean chat stream with starter prompts, inline Quote/Hold/Approval/Receipt cards, live SSE progress indicator, subtle Phoenix/Jaeger/Dozzle links per message, a collapsible **⚙ Fault Lab** drawer for workshop failure simulations, and a **Real Tools ▾** menu linking to LangGraph Studio, Phoenix, Jaeger, Dozzle, Redis Commander, Swagger `/docs`, and Duffel. |

---

## 4. How It Connects to the Rest of the App
- Served directly by [`coordinator/main.py`](../main.py) at `GET /`.
- Talks to:
  - `GET /api/health` — Loads LLM mode, cache backend, and external tool URLs.
  - `POST /api/runs` — Starts a new LangGraph trip run.
  - `POST /api/runs/{run_id}/resume` — Sends HITL approvals, destination replies, edits, rejections, or disruption triggers.
  - `GET /api/runs/{run_id}/stream` — Streams live workflow progress over Server-Sent Events (SSE).

---

## 5. Try It Yourself
1. Start the app (`docker compose up -d` or `uvicorn coordinator.main:app --port 8000`).
2. Open **http://localhost:8000** in your browser and click **3-Day Istanbul Trip ($600)** or type your own travel request.
