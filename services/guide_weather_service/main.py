"""Isolated Guide, Policy RAG, Weather, FX & MCP Workspace Service (port 8003).

Demonstrates:
- Pillar 2 (Explainability): Real TF-IDF RAG over `data/policies/*.md` with authority
  and effective-date conflict resolution (`POL-BAG-2026` wins over `POL-BAG-2025`).
- Pillar 3 (Isolation): Separate microservice for weather/FX/MCP workspace writes.
- Pillar 5 (Fault Containment): Weather supports `simulate_failure=True` (HTTP 503) so the
  Coordinator proves it can isolate optional lookup failures without crashing the trip.
- MCP JSON-RPC 2.0: Exposes `tools/list` and `tools/call` (`calendar.create_event`,
  `workspace.save_dossier`), writing real JSON files into `DATA_DIR`.

Learn more in the educational guides:
  docs/02-explainability.md
  docs/03-isolation-docker.md
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from services.guide_weather_service.rag import LocalPolicyRAG
from shared.schemas import WeatherSummary
from shared.telemetry import get_tracer, install_fastapi_tracing_middleware, setup_telemetry

SERVICE_NAME = "guide-weather-service"
setup_telemetry(SERVICE_NAME)

app = FastAPI(title="Istanbul Guide, Weather & MCP Service", version="1.0.0")
install_fastapi_tracing_middleware(app, SERVICE_NAME)
tracer = get_tracer(__name__, service_name=SERVICE_NAME)

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
POLICIES_DIR = Path(os.getenv("POLICIES_DIR", str(BASE_DIR / "data" / "policies")))
RAG_INDEX = LocalPolicyRAG(POLICIES_DIR)

CITY_COORDS: dict[str, tuple[float, float]] = {
    "Istanbul": (41.0082, 28.9784),
    "Lisbon": (38.7223, -9.1393),
    "Cappadocia": (38.6431, 34.8289),
}

FALLBACK_FX: dict[str, float] = {"USD": 1.0, "EUR": 1.10, "GBP": 1.28}


class WeatherRequest(BaseModel):
    destination: str = "Istanbul"
    simulate_failure: bool = False


class FXRequest(BaseModel):
    amount: float = Field(..., gt=0)
    from_currency: str = Field(default="EUR", pattern=r"^(USD|EUR|GBP)$")
    to_currency: str = Field(default="USD", pattern=r"^USD$")


class RAGSearchRequest(BaseModel):
    query: str = Field(..., min_length=2)
    top_k: int = Field(default=3, ge=1, le=10)


class MCPRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: str | int = 1
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}


@app.post("/weather")
async def get_weather(req: WeatherRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("guide_service.weather") as span:
        span.set_attribute("weather.destination", req.destination)
        span.set_attribute("weather.simulate_failure", req.simulate_failure)

        if req.simulate_failure:
            raise HTTPException(
                status_code=503,
                detail="Simulated Open-Meteo 503 outage (test Fault Containment Barrier)",
            )

        use_live = os.getenv("USE_LIVE_WEATHER", "true").lower() == "true"
        fallback = WeatherSummary(
            destination=req.destination,
            condition="Mild & sunny with Bosphorus breeze",
            temp_c_range="17°C - 23°C",
            advisory="Light jacket recommended for evening ferry crossing.",
            source="fixture",
        )
        if not use_live:
            return fallback.model_dump()

        lat, lon = CITY_COORDS.get(req.destination, CITY_COORDS["Istanbul"])
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "daily": "temperature_2m_max,temperature_2m_min",
                        "timezone": "auto",
                        "forecast_days": 3,
                    },
                )
                resp.raise_for_status()
                daily = resp.json()["daily"]
                t_min = round(min(daily["temperature_2m_min"]))
                t_max = round(max(daily["temperature_2m_max"]))
                return WeatherSummary(
                    destination=req.destination,
                    condition="Live 3-day Open-Meteo forecast",
                    temp_c_range=f"{t_min}°C - {t_max}°C",
                    advisory="Live snapshot from Open-Meteo API.",
                    source="live-api:open-meteo",
                ).model_dump()
        except Exception:
            fallback.source = "fixture-fallback"
            return fallback.model_dump()


@app.post("/fx")
async def convert_fx(req: FXRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("guide_service.fx") as span:
        cur = req.from_currency.upper()
        span.set_attribute("fx.from", cur)
        if cur == "USD":
            return {"amount_usd": round(req.amount, 2), "rate": 1.0, "source": "identity"}

        use_live = os.getenv("USE_LIVE_FX", "true").lower() == "true"
        rate = FALLBACK_FX.get(cur, 1.0)
        source = "fixture"
        if use_live:
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    resp = await client.get(
                        "https://api.frankfurter.app/latest",
                        params={"from": cur, "to": "USD"},
                    )
                    resp.raise_for_status()
                    rate = round(float(resp.json()["rates"]["USD"]), 4)
                    source = "live-api:frankfurter"
            except Exception:
                source = "fixture-fallback"

        return {
            "amount_usd": round(req.amount * rate, 2),
            "rate": rate,
            "source": source,
        }


@app.post("/rag/search")
async def search_policies(req: RAGSearchRequest) -> dict[str, Any]:
    with tracer.start_as_current_span("guide_service.rag_search") as span:
        span.set_attribute("rag.query", req.query)
        citations = RAG_INDEX.search(req.query, top_k=req.top_k)
        span.set_attribute("rag.hit_count", len(citations))
        return {"citations": [c.model_dump() for c in citations]}


# ---------------------------------------------------------------------------
# MCP JSON-RPC 2.0 Workspace Server (Slide 10, 12, 15)
# ---------------------------------------------------------------------------
def _append_json_record(filename: str, entry: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / filename
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    except Exception:
        existing = []
    existing.append(entry)
    path.write_text(json.dumps(existing[-50:], indent=2), encoding="utf-8")


@app.post("/mcp")
async def handle_mcp(req: MCPRequest) -> dict[str, Any]:
    """Minimal JSON-RPC 2.0 MCP endpoint for workspace tool discovery & execution."""
    with tracer.start_as_current_span("guide_service.mcp") as span:
        span.set_attribute("mcp.method", req.method)
        if req.method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {
                    "server": "mcp://istanbul-workspace-v1",
                    "tools": [
                        {
                            "name": "calendar.create_event",
                            "description": "Persist confirmed trip dates to the traveler calendar store.",
                        },
                        {
                            "name": "workspace.save_dossier",
                            "description": "Save verified traveler dossier JSON to persistent workspace.",
                        },
                    ],
                },
            }

        if req.method == "tools/call":
            tool_name = req.params.get("name", "")
            args = req.params.get("arguments", {})
            span.set_attribute("mcp.tool_name", tool_name)

            if tool_name == "calendar.create_event":
                event = {
                    "event_id": f"CAL-{args.get('run_id', 'RUN')[-6:].upper()}",
                    "title": args.get("title", "Istanbul 3-Day Trip"),
                    "start_date": args.get("start_date", "2026-05-10"),
                    "end_date": args.get("end_date", "2026-05-13"),
                    "receipt_code": args.get("receipt_code"),
                    "synced_at": datetime.now(timezone.utc).isoformat(),
                }
                _append_json_record("calendar_events.json", event)
                return {"jsonrpc": "2.0", "id": req.id, "result": {"status": "created", "event": event}}

            if tool_name == "workspace.save_dossier":
                record = {
                    "dossier_id": f"DOS-{args.get('run_id', 'RUN')[-6:].upper()}",
                    "run_id": args.get("run_id"),
                    "summary": args.get("summary", ""),
                    "saved_at": datetime.now(timezone.utc).isoformat(),
                }
                _append_json_record("dossiers.json", record)
                return {"jsonrpc": "2.0", "id": req.id, "result": {"status": "saved", "dossier": record}}

            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "error": {"code": -32601, "message": f"Unknown MCP tool: {tool_name}"},
            }

        return {
            "jsonrpc": "2.0",
            "id": req.id,
            "error": {"code": -32601, "message": f"Unsupported MCP method: {req.method}"},
        }
