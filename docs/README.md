# Learning Hub — Chapter 3 Production Multi-Agent Engineering

Welcome! If you are new to LangGraph, Docker, OpenTelemetry, or multi-agent architectures, start here. Every file in this repository includes a link back to the guide that explains *why* that pattern exists and *how* it works.

## Recommended Reading Order

0. **[Step-by-Step Setup for Beginners](../README.md#step-by-step-setup-for-beginners)** — Start here if you have not cloned, configured `.env`, and run the app yet (covers macOS, Linux, Windows, Docker, and local Python).
1. **[06 · LangGraph Workflow Walkthrough](06-langgraph-walkthrough.md)** — See how the visual workflow diagram maps line-by-line into `TripState` and `coordinator/graph.py`.
2. **[01 · Observability & Trajectory Evaluation](01-observability.md)** — Understand why `print()` breaks down in multi-agent systems and how to inspect real OpenTelemetry & OpenInference spans in **Jaeger** and **Arize Phoenix**.
3. **[02 · Explainability: ReAct & Grounded RAG](02-explainability.md)** — Learn how specialists "think out loud" and resolve conflicting policy bulletins (`POL-BAG-2026` vs `POL-BAG-2025`).
4. **[03 · Container Isolation, MCP & A2A](03-isolation-docker.md)** — Read a beginner-friendly breakdown of our 15-line Dockerfiles, Docker Compose networking, MCP JSON-RPC, and A2A Agent Cards.
5. **[04 · Scalability: Parallelism, Redis, Pruning & Routing](04-scalability.md)** — See how async fan-out, caching, context pruning, and Fast vs. Reasoning model routing prevent bottlenecks.
6. **[05 · Fault Tolerance & Guardrails](05-fault-tolerance.md)** — Master Pydantic contracts, jittered retries, Backup GDS fallback, compensating rollbacks, idempotency, and PII redaction.

---

## Curated Free Learning Resources

### Python, FastAPI & Pydantic v2
- [FastAPI Official Tutorial](https://fastapi.tiangolo.com/tutorial/) — Clear, interactive guide to async endpoints and dependency injection.
- [Pydantic v2 Documentation](https://docs.pydantic.dev/latest/) — Why strict schemas ("Contracts Before Prompts") stop silent LLM JSON bugs.

### Multi-Agent Orchestration & Protocols
- [LangGraph Concepts & Human-in-the-Loop](https://langchain-ai.github.io/langgraph/concepts/) — How state graphs, reducers, checkpointers, and `interrupt()` work.
- [Model Context Protocol (MCP) Specification](https://modelcontextprotocol.io/introduction) — Standard JSON-RPC interface for connecting agents to workspace tools.
- [Agent2Agent (A2A) Protocol Overview](https://google.github.io/A2A/) — How external peer agents publish `/.well-known/agent.json` Agent Cards and execute async tasks.

### Observability, Caching & Containers
- [OpenTelemetry Python Getting Started](https://opentelemetry.io/docs/languages/python/getting-started/) — Traces, spans, attributes, and W3C `traceparent` context propagation.
- [Jaeger Tracing Documentation](https://www.jaegertracing.io/docs/) — Visualizing distributed microservice waterfalls.
- [Arize Phoenix Documentation](https://docs.arize.com/phoenix) — Inspecting OpenInference LLM, RAG Retriever, and Agent spans.
- [Docker & Docker Compose Quickstart](https://docs.docker.com/compose/gettingstarted/) — Running multi-container apps with healthchecks and isolated networks.
- [Redis Python (`redis-py` asyncio)](https://redis.readthedocs.io/en/stable/examples/asyncio_examples.html) — Caching and priority queues in async Python.

### LLM & Live Travel Sandbox APIs
- [Google Gemini API (`google-genai` SDK)](https://ai.google.dev/gemini-api/docs/structured-output) — Structured JSON output with Pydantic schemas.
- [Duffel Flights API Docs](https://duffel.com/docs) — Real flight search, hold orders (`type="hold"`), and cancellations in free sandbox mode (`duffel_test_...`).
- [LiteAPI / Nuitée Hotel API Docs](https://docs.liteapi.travel) — Real hotel rates, prebooking, booking, and cancellations in free sandbox mode (`sand_...`).
