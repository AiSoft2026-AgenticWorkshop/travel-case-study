# `data/` — Knowledge Base & Local Runtime Storage

## 1. What Is This Folder?
This folder holds two very different kinds of files:
1. **Permanent Policy Knowledge Base ([`policies/`](policies/README.md)):** Real Markdown travel rules checked into Git that the RAG system searches.
2. **Temporary Runtime Files (auto-created when you run the app):** Local database and JSON files created while you test bookings—these are ignored by Git (`.gitignore`) so your personal test runs never clutter the repository.

---

## 2. Why Does It Exist?
- **Persistent Checkpoints (Pillar 4):** When LangGraph pauses at a Human-in-the-Loop approval step, it saves the exact conversation state into `checkpoints.db` (SQLite) so you can even restart the server and still resume!
- **Real Workspace Side Effects (Pillar 3 · MCP):** When `guide-weather-service` runs its MCP `calendar.create_event` tool, it saves real JSON records here instead of only pretending in a `print()` statement.

---

## 3. What Every File / Subfolder Does

| Item | Checked into Git? | Plain-English Purpose |
|---|---|---|
| [`policies/`](policies/README.md) | **Yes** | Contains the 5 Markdown travel policy bulletins searched by `guide-weather-service` (`rag.py`). |
| `checkpoints.db` *(created at runtime)* | No (`.gitignore`) | SQLite database storing paused and completed LangGraph thread states (`AsyncSqliteSaver`). |
| `calendar_events.json` *(created at runtime)* | No (`.gitignore`) | Confirmed trip calendar events written by the MCP tool `calendar.create_event`. |
| `dossiers.json` *(created at runtime)* | No (`.gitignore`) | Optional saved itinerary dossiers written by the MCP tool `workspace.save_dossier`. |

---

## 4. How It Connects to the Rest of the App
- `coordinator/main.py` reads/writes `CHECKPOINT_DB_PATH` (defaults to `./data/checkpoints.db` locally, or a Docker volume `/app/data/checkpoints.db` in Docker).
- `services/guide_weather_service/main.py` reads `data/policies/` and writes `calendar_events.json` and `dossiers.json` inside `DATA_DIR`.

---

## 5. Try It Yourself (Reset Local State)
If you ever want a completely fresh local database, it is **100% safe** to delete the auto-generated runtime files (just don't delete `policies/`!):
```bash
rm -f data/checkpoints.db* data/calendar_events.json data/dossiers.json
```
