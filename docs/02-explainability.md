# 02 · Explainability: Auditable ReAct Trails & Grounded RAG (Pillar 2)

**Code files:** [`services/guide_weather_service/rag.py`](../services/guide_weather_service/rag.py) · [`coordinator/graph.py`](../coordinator/graph.py)

## 1. The Ad-Hoc Trap: The "Black-Box" Oracle
When an agent just replies *"Book flight TK204 and visit Basilica Cistern"*, a human reviewer has no proof of:
- **Why** Basilica Cistern was chosen instead of Topkapi Palace,
- **Which** policy document it read (an outdated 2025 PDF or the current 2026 bulletin?),
- **Why** it triggered an A2A airline rebooking API.

## 2. Structured ReAct Decision Trails
Every specialist node in [`coordinator/graph.py`](../coordinator/graph.py) appends a [`ReActStep`](../shared/schemas.py) object with five explicit fields:
1. **Question:** What problem is this specialist solving right now?
2. **Thought:** Why is it choosing the next tool or reasoning check?
3. **Action & Action Input:** Exact tool/API name and validated JSON arguments.
4. **Observation:** What the external tool or RAG index actually returned.
5. **Final Answer (+ Citations):** The verified decision passed back to `TripState`.

In the Web UI, open **Explainability (ReAct & RAG)** to audit the full chain of decisions.

## 3. Grounded RAG with Authority & Effective-Date Conflict Resolution
Look inside [`data/policies/`](../data/policies/):
- `POL-BAG-2025.md` (`authority: 1`, `effective_date: 2025-01-01`): 7kg carry-on, **no personal item**.
- `POL-BAG-2026.md` (`authority: 3`, `effective_date: 2026-03-01`): 8kg cabin bag **PLUS** 1 small personal item and 20kg checked bag.

Both files match the keywords *"Anatolia Sky carry-on"*. A naive vector search can accidentally surface the obsolete 2025 rule!

In [`services/guide_weather_service/rag.py`](../services/guide_weather_service/rag.py):
1. We tokenize the Markdown policy files and compute transparent **TF-IDF cosine similarity** in pure Python (no giant black-box framework needed so beginners can read every line).
2. We sort matches by `(round(similarity, 1), authority, effective_date)` in descending order.
3. Because `POL-BAG-2026` has `authority=3` and `effective_date=2026-03-01`, it **always wins** over `POL-BAG-2025`.

## 4. Reflection on Museum Closures (`POL-MUSEUM-2026`)
Our Istanbul trip spans `2026-05-10` (Sunday) to `2026-05-13` (Wednesday). May 12, 2026 is a **Tuesday**, when Topkapi Palace is closed! The Budget & Logic Critic (`quote_and_budget_node`) checks `POL-MUSEUM-2026` and swaps Tuesday's museum visit to **Basilica Cistern**, attaching `[POL-MUSEUM-2026]` to the final dossier.
