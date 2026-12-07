# `services/guide_weather_service/` — Guide, Policy RAG, Weather & MCP (`:8003`)

## 1. What Is This Folder?
This folder is a standalone microservice running on port `8003` that gives the travel agent **local knowledge and workspace tools**:
1. **Weather & Currency (`POST /weather`, `POST /fx`):** Calls real free public APIs ([Open-Meteo](https://open-meteo.com/) and [Frankfurter](https://www.frankfurter.app/)) with automatic offline fallbacks—plus a `503` switch to prove **Fault Containment** (if weather fails, the trip still succeeds!).
2. **Policy Search / RAG (`POST /rag/search`):** Searches Markdown policy files in [`data/policies/`](../../data/policies/README.md) so the AI cites real rules instead of guessing.
3. **MCP Workspace Server (`POST /mcp`):** Implements the **Model Context Protocol (JSON-RPC 2.0)** so confirmed trips are saved to a persistent calendar file (`data/calendar_events.json`).

---

## 2. Why Does It Exist?
- **Pillar 2 (Explainability & Grounded RAG):** Beginners often assume RAG requires a complex external vector database. `rag.py` implements **transparent TF-IDF keyword scoring in ~100 lines of pure Python**—and shows how to resolve conflicting policies by sorting on `authority` and `effective_date` (so `POL-BAG-2026` beats `POL-BAG-2025`).
- **Pillar 3 (MCP Protocol):** Demonstrates how an agent discovers tools dynamically (`tools/list`) and invokes them (`tools/call`) over standard JSON-RPC 2.0.

---

## 3. What Every File Inside Does

| File | Plain-English Purpose |
|---|---|
| [`main.py`](main.py) | **FastAPI Server:** Implements `/weather`, `/fx`, `/rag/search`, `/mcp` (`tools/list`, `tools/call`), `GET /inspector` (JSON state), and redirects `GET /` to Swagger `/docs`, while logging RAG/MCP activity for Dozzle. |
| [`rag.py`](rag.py) | **Pure-Python TF-IDF Policy Retriever:** Reads `data/policies/*.md` (skipping `README.md`), parses metadata (`doc_id`, `authority`, `effective_date`), scores queries, and ranks newer authoritative policies above outdated ones. |
| [`Dockerfile`](Dockerfile) | **Container Blueprint:** Builds the isolated non-root `guide-weather-service` container exposing port `8003` and copying `data/policies/`. |
| [`__init__.py`](__init__.py) | Marks `services.guide_weather_service` as a Python package. |

---

## 4. How It Connects to the Rest of the App
- Reads policy Markdown documents from [`data/policies/`](../../data/policies/README.md).
- Writes confirmed calendar events and dossiers to [`data/`](../../data/README.md).
- Emits OpenInference `RETRIEVER` spans (including `retrieval.documents.*` attributes) and `TOOL` spans to **Jaeger** and **Arize Phoenix**.

---

## 5. Try It Yourself
- **Swagger API & Official MCP Inspector:** Open **http://localhost:8003/docs** to test `/rag/search` and `/mcp`, inspect `RETRIEVER` spans in **Arize Phoenix (`:6006`)**, or run `npx @modelcontextprotocol/inspector` against `http://localhost:8003/mcp`.
- **Standalone without Docker:**
  ```bash
  uvicorn services.guide_weather_service.main:app --reload --port 8003
  ```
  Then visit **http://localhost:8003/docs**.
