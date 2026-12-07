# 06 · LangGraph Workflow Walkthrough

**Code files:** [`coordinator/state.py`](../coordinator/state.py) · [`coordinator/graph.py`](../coordinator/graph.py)

If you are new to LangGraph, this guide maps every box in the Case Study architecture diagram directly to Python code.

## 1. Shared State (`TripState` in `coordinator/state.py`)
LangGraph passes a dictionary (`TripState`) from node to node. Because `trip_brief` fans out to three parallel nodes (`search_flights`, `search_hotels`, `search_guide_weather`), any field they all write to must use a **reducer**:
```python
react_trace: Annotated[list[dict[str, Any]], operator.add]
events: Annotated[list[dict[str, Any]], operator.add]
```
`Annotated[list, operator.add]` tells LangGraph: *"Instead of overwriting, concatenate the lists returned by parallel branches!"*

## 2. Node-by-Node Map

| Diagram Node | Python Function | What It Does |
| --- | --- | --- |
| **Request** | `intake_node` | Runs `check_input_guardrail()`; halts early if restricted. |
| **Route** | `route_node` | Fast LLM tier checks if destination is present (`plan` vs `missing`). |
| **Ask Detail** | `ask_detail_node` | Calls `interrupt()` to pause and ask the traveler for a destination. |
| **Trip Brief** | `trip_brief_node` | Fast LLM tier builds validated `TripBrief`; fans out to 3 parallel nodes. |
| **Flights** | `search_flights_node` | Checks Redis cache, calls `flight-service` with retry + Backup GDS fallback. |
| **Hotels** | `search_hotels_node` | Checks Redis cache, calls `hotel-service` with sold-out fallback. |
| **Guide & RAG** | `search_guide_weather_node` | Calls Weather inside Fault Containment Barrier + TF-IDF policy RAG. |
| **Quote & Budget** | `quote_and_budget_node` | Reasoning LLM Critic audits dates/Tuesday museum closure & hard cap. |
| **Shortfall Ask** | `shortfall_ask_node` | Calls `interrupt()` when total > cap; loops back on `raise_budget`. |
| **Prepare Hold** | `prepare_hold_node` | Places atomic flight+hotel holds (with rollback on failure) **before** HITL. |
| **Hold & Approve** | `hold_and_approve_node` | Pure `interrupt()` gating `approve_quote`, `edit_quote`, or `reject_quote`. |
| **Edit Quote** | `edit_quote_node` | Releases old hold, switches to `-$15` Lite activity, bumps `quote.version`. |
| **Release Hold** | `release_hold_node` | Releases all holds with `0` confirmations and ends run. |
| **Confirmed** | `confirm_booking_node` | Confirms holds idempotently, syncs MCP calendar, runs PII guardrail & Eval. |
| **Disruption?** | `disruption_gate_node` | Post-booking `interrupt()` waiting for cancellation event or `end_scenario`. |
| **Replan Flight** | `replan_flight_node` | Preempts P0 queue, preserves confirmed hotel, calls A2A agent, loops to `quote_and_budget`. |

## 3. Why `prepare_hold` Is Separate from `hold_and_approve`
When LangGraph hits `interrupt(payload)` inside a node, it pauses execution. When the user later resumes with `Command(resume=...)`, **LangGraph re-runs that node from the top** so `interrupt()` can return the user's answer!

If we had placed HTTP hold calls inside `hold_and_approve_node`, resuming would call the hold API twice. By putting `atomic_place_holds()` in `prepare_hold_node` and keeping `hold_and_approve_node` **pure** (only calling `interrupt()` + returning `Command(goto=...)`), side effects execute **exactly once**.

## 4. Inspecting the Live Graph & LangGraph Studio
- **Compiled Mermaid View (`GET /api/graph/mermaid`):** Call `GET http://localhost:8000/api/graph/mermaid` (or execute it in Swagger at `http://localhost:8000/docs`) to view the live topology exported directly via `StateGraph.get_graph(xray=True).draw_mermaid()`.
- **LangGraph Studio (`langgraph.json` + `coordinator/studio.py`):** Install the optional studio extras and launch the interactive graph debugger on port `2024`:
  ```bash
  pip install -e ".[studio]"
  langgraph dev
  ```
  Studio lets you run `istanbul_travel` directly, pause at every `interrupt()`, inspect state diffs, and time-travel checkpoints.
