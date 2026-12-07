# `data/policies/` — Grounded RAG Policy Corpus

## 1. What Is This Folder?
This folder is the **official travel rulebook** read by our RAG (Retrieval-Augmented Generation) engine in [`services/guide_weather_service/rag.py`](../../services/guide_weather_service/rag.py).

Instead of letting an AI invent baggage allowances, museum opening hours, or cancellation rules from memory, the agent searches these plain Markdown files and cites exact document IDs like `[POL-BAG-2026]`.

---

## 2. Why Does It Exist? (**Pillar 2: Explainability & Conflict Resolution**)
Notice that there are **two** baggage files: `POL-BAG-2025.md` and `POL-BAG-2026.md`!
In real companies, old policy documents often linger in a shared drive alongside newer updates. Every file here starts with a small metadata header:
```text
doc_id: POL-BAG-2026
title: Anatolia Sky 2026 Updated Carry-On & Checked Baggage Policy
effective_date: 2026-01-15
authority: 2
```
`rag.py` sorts matching policies by **`authority` (higher wins)** and **`effective_date` (newer wins)**, ensuring the agent always trusts `POL-BAG-2026` over the outdated `POL-BAG-2025` bulletin!

---

## 3. What Every File Inside Does

| File | Authority / Date | Plain-English Purpose |
|---|---|---|
| [`POL-BAG-2025.md`](POL-BAG-2025.md) | `authority: 1`, `2025-02-01` | **Legacy (Outdated) Baggage Rule:** Old rule listing 15kg checked bag—kept intentionally to prove `rag.py` supersedes it with the 2026 policy. |
| [`POL-BAG-2026.md`](POL-BAG-2026.md) | `authority: 2`, `2026-01-15` | **Current Baggage Rule:** Authoritative 2026 rule granting 1 carry-on + 20kg checked bag on Economy Flex (`IST-TK204`). |
| [`POL-CANCEL-2026.md`](POL-CANCEL-2026.md) | `authority: 2`, `2026-01-01` | **Disruption & Rebooking Rule:** Explains airline credit (`$260`) on cancelled flights, preserving confirmed hotels, and triggering `P0` preemption. |
| [`POL-HOTEL-2026.md`](POL-HOTEL-2026.md) | `authority: 2`, `2026-01-01` | **Hotel Alignment & Fallback Rule:** Requires hotel check-in to match flight arrival (`2026-05-10`) and defines fallback to Karakoy if Sultanahmet sells out. |
| [`POL-MUSEUM-2026.md`](POL-MUSEUM-2026.md) | `authority: 2`, `2026-01-10` | **Istanbul Tuesday Closure Rule:** Warns that Topkapi Palace is closed on Tuesdays (`2026-05-12`) and schedules Basilica Cistern & Spice Bazaar instead. |

*(Note: `rag.py` explicitly skips `README.md` so this guide never appears in search results.)*

---

## 4. How It Connects to the Rest of the App
- Loaded at startup by `LocalPolicyRAG` in [`services/guide_weather_service/rag.py`](../../services/guide_weather_service/rag.py).
- Searched during `search_guide_weather_node` in [`coordinator/graph.py`](../../coordinator/graph.py) and interactively via Swagger UI (`POST /rag/search`) at `http://localhost:8003/docs` (with `RETRIEVER` spans visible in Arize Phoenix at `http://localhost:6006`).

---

## 5. Try It Yourself
Add a new file like `POL-VISA-2026.md` with the 4-line header (`doc_id`, `title`, `effective_date`, `authority`), restart `guide-weather-service`, and test searching for it via `POST /rag/search` at **http://localhost:8003/docs**!
