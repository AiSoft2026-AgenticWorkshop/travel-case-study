# 04 · Scalability in Production (Pillar 4)

**Code files:** [`coordinator/llm_router.py`](../coordinator/llm_router.py) · [`coordinator/cache_store.py`](../coordinator/cache_store.py) · [`coordinator/graph.py`](../coordinator/graph.py)

## 1. Async & Parallel Fan-Out (No Blocking Scripts)
An ad-hoc synchronous script calls Flights, then waits, then calls Hotels, then waits, then calls Weather. Total latency is `Flights + Hotels + Weather`.

In [`coordinator/graph.py`](../coordinator/graph.py), `trip_brief` fans out concurrently to:
- `search_flights`
- `search_hotels`
- `search_guide_weather`

LangGraph executes all three nodes in parallel and merges their outputs into `TripState` using `operator.add` list reducers before running `quote_and_budget`.

## 2. Stateless Workers + Persistent Checkpoints (`AsyncSqliteSaver`)
Long-running Human-in-the-Loop approvals cannot live only in Python RAM—if the server restarts while waiting for the traveler, RAM state is lost.
- [`coordinator/main.py`](../coordinator/main.py) compiles the graph with LangGraph's `AsyncSqliteSaver` (`./data/checkpoints.db`).
- Every pause (`ask_detail`, `shortfall_ask`, `hold_and_approve`, `disruption_gate`) saves a durable checkpoint keyed by `thread_id = run_id`, so worker processes stay stateless.

## 3. Redis Response Caching (Try This Experiment!)
[`coordinator/cache_store.py`](../coordinator/cache_store.py) connects to `redis://redis:6379/0` (with transparent in-memory fallback when running outside Docker):
1. On **Run 1**, `search_flights` and `search_hotels` miss the cache (`cache.hit=false`), call the downstream microservices over HTTP, and store results in Redis with a 120s TTL.
2. On **Run 2** (within 120s), `search_flights` and `search_hotels` get a **Redis Cache HIT** (`cache.hit=true`), skipping redundant microservice calls! Compare the two traces in Jaeger UI (`:16686`).

## 4. Context Pruning (`prune_context`)
As multi-turn conversations grow, passing full raw histories hits token limits and inflates cost.
- `prune_context()` in [`coordinator/llm_router.py`](../coordinator/llm_router.py) always preserves the `system` prompt and retains only the newest messages that fit within `MAX_CONTEXT_TOKENS` (default `2000`), logging `context.pruned_tokens` to OpenTelemetry.

## 5. Smart Model Routing (Fast Tier vs. Reasoning Tier)
Using a heavy reasoning model for every trivial classification step wastes money and latency (Chapter 3, Fig. 3.6):
- **Fast Tier** (`FAST_MODEL`, e.g., `gemini-3.5-flash-lite` / `gpt-4o-mini`): used in `route` and `trip_brief` for fast classification and JSON extraction.
- **Reasoning Tier** (`REASONING_MODEL`, e.g., `gemini-3.5-flash` / `gpt-4o`): used in `quote_and_budget` (Critic audit) and `confirm_booking` (verified dossier synthesis).

Check **Arize Phoenix** (`http://localhost:6006`) or `GET /api/runs/{run_id}` (`llm_usage`) to see each call's tier, model, token count, and estimated USD cost.
