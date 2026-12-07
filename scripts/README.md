# `scripts/` — Beginner Terminal Walkthrough Scripts

## 1. What Is This Folder?
This folder contains runnable helper scripts you can execute straight from your terminal—**no browser and no Docker required**.

---

## 2. Why Does It Exist?
Sometimes you want to watch the entire multi-agent workflow run from start to finish in 1 second inside your terminal (for example, to see how many OpenTelemetry spans, ReAct steps, and RAG citations a scenario produces, or to verify your setup before opening the Web UI).

---

## 3. What Every File Inside Does

| File | Plain-English Purpose |
|---|---|
| [`demo_cli.py`](demo_cli.py) | **Interactive CLI Runner:** Runs the real compiled LangGraph workflow in-memory (`SERVICE_MODE=local`, `LLM_PROVIDER=mock` by default) and automatically steps through the Human-in-the-Loop checkpoints for 5 preset scenarios, printing the ReAct steps, RAG citations, OpenTelemetry span count, and 5-invariant Trajectory Evaluator score. |
| [`live_examples/`](live_examples/README.md) | **Standalone Live API Code Examples:** 4 short, single-purpose Python scripts calling Gemini LLM (`ThinkingConfig`), Duffel Flights v2 (Search -> Hold -> Confirm/Pay -> Cancel), Open-Meteo Weather & Frankfurter FX, and Policy RAG + MCP JSON-RPC directly via code (with optional `--phoenix` OpenInference tracing). |

---

## 4. How It Connects to the Rest of the App
- Imports `build_travel_graph` from [`coordinator/graph.py`](../coordinator/graph.py) and `setup_telemetry` / `get_spans_for_run` from [`shared/telemetry.py`](../shared/telemetry.py).
- Uses the exact same code paths as the FastAPI server and Web Dashboard.

---

## 5. Try It Yourself
With your `.venv` activated, run any of the 5 built-in scenarios:
```bash
# 1. Standard happy-path booking
python scripts/demo_cli.py --scenario happy

# 2. Return flight cancelled (+$15 net fare difference -> stays under $600 cap)
python scripts/demo_cli.py --scenario disruption-15

# 3. Return flight cancelled (+$25 net -> $605 shortfall -> raises budget cap -> 5/5 eval)
python scripts/demo_cli.py --scenario disruption-25

# 4. Persistent flight 503 + weather 503 outage (proves fallback + fault containment)
python scripts/demo_cli.py --scenario fault-fallback

# 5. Hotel hold 500 error (proves atomic rollback releasing the flight hold)
python scripts/demo_cli.py --scenario rollback
```

For standalone code calling each real external API directly (Gemini, Duffel flights lifecycle, Open-Meteo/Frankfurter, and RAG/MCP), see [`scripts/live_examples/README.md`](live_examples/README.md).
