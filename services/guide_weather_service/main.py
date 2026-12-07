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
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from services.guide_weather_service.rag import LocalPolicyRAG
from shared.schemas import WeatherSummary
from shared.service_ui import render_service_console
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
_RECENT_EVENTS: deque[dict[str, Any]] = deque(maxlen=40)
_STATS: dict[str, int] = {
    "weather_calls": 0,
    "fx_calls": 0,
    "rag_searches": 0,
    "mcp_calls": 0,
}


def _record_event(kind: str, detail: str, status: str = "ok") -> None:
    _RECENT_EVENTS.appendleft(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "detail": detail,
            "status": status,
        }
    )


def _read_json_list(filename: str) -> list[dict[str, Any]]:
    path = DATA_DIR / filename
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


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
    _STATS["weather_calls"] += 1
    with tracer.start_as_current_span("guide_service.weather") as span:
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "guide_service.weather")
        span.set_attribute("input.value", f"dest={req.destination}, sim_fail={req.simulate_failure}")
        span.set_attribute("weather.destination", req.destination)
        span.set_attribute("weather.simulate_failure", req.simulate_failure)

        if req.simulate_failure:
            _record_event("weather", f"Simulated 503 outage for {req.destination}", status="err")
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
            out = fallback.model_dump()
            span.set_attribute("output.value", json.dumps(out))
            _record_event("weather", f"{req.destination}: {out['temp_c_range']} ({out['source']})")
            return out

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
                out = WeatherSummary(
                    destination=req.destination,
                    condition="Live 3-day Open-Meteo forecast",
                    temp_c_range=f"{t_min}°C - {t_max}°C",
                    advisory="Live snapshot from Open-Meteo API.",
                    source="live-api:open-meteo",
                ).model_dump()
                span.set_attribute("output.value", json.dumps(out))
                _record_event("weather", f"{req.destination}: {out['temp_c_range']} ({out['source']})")
                return out
        except Exception:
            fallback.source = "fixture-fallback"
            out = fallback.model_dump()
            span.set_attribute("output.value", json.dumps(out))
            _record_event("weather", f"{req.destination}: {out['temp_c_range']} ({out['source']})", status="wait")
            return out


@app.post("/fx")
async def convert_fx(req: FXRequest) -> dict[str, Any]:
    _STATS["fx_calls"] += 1
    with tracer.start_as_current_span("guide_service.fx") as span:
        cur = req.from_currency.upper()
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", "guide_service.fx")
        span.set_attribute("input.value", f"{req.amount} {cur} -> USD")
        span.set_attribute("fx.from", cur)
        if cur == "USD":
            out = {"amount_usd": round(req.amount, 2), "rate": 1.0, "source": "identity"}
            span.set_attribute("output.value", json.dumps(out))
            _record_event("fx", f"{req.amount} {cur} = ${out['amount_usd']} ({out['source']})")
            return out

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

        out = {
            "amount_usd": round(req.amount * rate, 2),
            "rate": rate,
            "source": source,
        }
        span.set_attribute("output.value", json.dumps(out))
        _record_event("fx", f"{req.amount} {cur} = ${out['amount_usd']} ({source})")
        return out


@app.post("/rag/search")
async def search_policies(req: RAGSearchRequest) -> dict[str, Any]:
    _STATS["rag_searches"] += 1
    with tracer.start_as_current_span("guide_service.rag_search") as span:
        span.set_attribute("openinference.span.kind", "RETRIEVER")
        span.set_attribute("input.value", req.query)
        span.set_attribute("rag.query", req.query)
        citations = RAG_INDEX.search(req.query, top_k=req.top_k)
        span.set_attribute("rag.hit_count", len(citations))
        span.set_attribute("output.value", json.dumps([c.doc_id for c in citations]))
        for idx, c in enumerate(citations):
            span.set_attribute(f"retrieval.documents.{idx}.document.id", c.doc_id)
            span.set_attribute(f"retrieval.documents.{idx}.document.content", c.excerpt[:500])
            span.set_attribute(f"retrieval.documents.{idx}.document.score", c.score)
            span.set_attribute(
                f"retrieval.documents.{idx}.document.metadata",
                json.dumps({"title": c.title, "authority": c.authority, "effective_date": c.effective_date}),
            )
        _record_event("rag", f"Query '{req.query[:40]}' -> {[c.doc_id for c in citations]}", status="edit")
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


_MCP_TOOLS = [
    {
        "name": "calendar.create_event",
        "description": "Persist confirmed trip dates to the traveler calendar store.",
    },
    {
        "name": "workspace.save_dossier",
        "description": "Save verified traveler dossier JSON to persistent workspace.",
    },
]


@app.post("/mcp")
async def handle_mcp(req: MCPRequest) -> dict[str, Any]:
    """Minimal JSON-RPC 2.0 MCP endpoint for workspace tool discovery & execution."""
    _STATS["mcp_calls"] += 1
    with tracer.start_as_current_span("guide_service.mcp") as span:
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", f"mcp.{req.method}")
        span.set_attribute("input.value", json.dumps({"method": req.method, "params": req.params})[:500])
        span.set_attribute("mcp.method", req.method)
        if req.method == "tools/list":
            res = {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {
                    "server": "mcp://istanbul-workspace-v1",
                    "tools": _MCP_TOOLS,
                },
            }
            span.set_attribute("output.value", json.dumps(res)[:500])
            _record_event("mcp", "tools/list -> 2 tools advertised", status="ok")
            return res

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
                res = {"jsonrpc": "2.0", "id": req.id, "result": {"status": "created", "event": event}}
                span.set_attribute("output.value", json.dumps(res)[:500])
                _record_event("mcp", f"calendar.create_event -> {event['event_id']}", status="ok")
                return res

            if tool_name == "workspace.save_dossier":
                record = {
                    "dossier_id": f"DOS-{args.get('run_id', 'RUN')[-6:].upper()}",
                    "run_id": args.get("run_id"),
                    "summary": args.get("summary", ""),
                    "saved_at": datetime.now(timezone.utc).isoformat(),
                }
                _append_json_record("dossiers.json", record)
                res = {"jsonrpc": "2.0", "id": req.id, "result": {"status": "saved", "dossier": record}}
                span.set_attribute("output.value", json.dumps(res)[:500])
                _record_event("mcp", f"workspace.save_dossier -> {record['dossier_id']}", status="ok")
                return res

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


@app.get("/inspector")
async def inspector_state() -> dict[str, Any]:
    """Live container-local state for the Guide, RAG & MCP Service Inspector UI."""
    calendar_events = _read_json_list("calendar_events.json")
    dossiers = _read_json_list("dossiers.json")
    policies = [
        {
            "doc_id": d["doc_id"],
            "title": d["title"],
            "authority": d["authority"],
            "effective_date": d["effective_date"],
            "body": d["body"],
        }
        for d in RAG_INDEX.docs
    ]
    return {
        "service": SERVICE_NAME,
        "port": 8003,
        "counts": {
            "policies_indexed": len(policies),
            "rag_searches": _STATS["rag_searches"],
            "mcp_calls": _STATS["mcp_calls"],
            "calendar_events": len(calendar_events),
            "dossiers": len(dossiers),
            "weather_calls": _STATS["weather_calls"],
            "fx_calls": _STATS["fx_calls"],
        },
        "policies": policies,
        "mcp_tools": _MCP_TOOLS,
        "calendar_events": list(reversed(calendar_events[-15:])),
        "dossiers": list(reversed(dossiers[-15:])),
        "recent_events": list(_RECENT_EVENTS),
    }


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def guide_inspector_ui() -> HTMLResponse:
    body = """
    <div class="kpi-grid" id="kpis"></div>

    <div class="grid-2">
      <div class="card">
        <h2>Interactive TF-IDF Policy RAG Playground</h2>
        <p class="muted">Test authority &amp; effective-date conflict resolution (e.g. <span class="mono">POL-BAG-2026</span> superseding <span class="mono">POL-BAG-2025</span>).</p>
        <div class="btn-row">
          <input id="rag-query" type="text" value="Anatolia Sky carry-on baggage cancellation" style="flex:1;min-width:220px;" />
          <button class="gold" onclick="runRagSearch()">Search Policies</button>
          <button class="secondary" onclick="document.getElementById('rag-query').value='Topkapi Palace Tuesday museum closed';runRagSearch()">Test Tuesday Rule</button>
        </div>
        <div id="rag-results" style="margin-top:10px;"><p class="muted">Click Search Policies to inspect TF-IDF + authority scores.</p></div>
      </div>

      <div class="card">
        <h2>MCP JSON-RPC Workspace Explorer (<span class="mono">/mcp</span>)</h2>
        <p class="muted">Inspect discovered MCP tools and live calendar/dossier records persisted by confirmed runs.</p>
        <div class="btn-row">
          <button onclick="callMcpList()">Invoke MCP tools/list</button>
        </div>
        <pre id="mcp-output">Click "Invoke MCP tools/list" to send a JSON-RPC 2.0 request.</pre>
        <h3 style="font-size:13px;margin:12px 0 6px;color:var(--navy);">Persisted Calendar Events</h3>
        <table>
          <thead><tr><th>Event ID</th><th>Title</th><th>Dates</th><th>Receipt</th></tr></thead>
          <tbody id="cal-body"><tr><td colspan="4" class="muted">No calendar events yet.</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <h2>Indexed Policy Corpus (<span class="mono">data/policies/*.md</span>)</h2>
        <table>
          <thead><tr><th>Doc ID</th><th>Title</th><th>Auth</th><th>Effective</th></tr></thead>
          <tbody id="policies-body"></tbody>
        </table>
      </div>

      <div class="card">
        <h2>Recent Service Activity</h2>
        <table>
          <thead><tr><th>Type</th><th>Detail</th><th>Time</th></tr></thead>
          <tbody id="events-body"><tr><td colspan="3" class="muted">Waiting for requests...</td></tr></tbody>
        </table>
      </div>
    </div>
    """
    script = """
    async function runRagSearch() {
      const q = document.getElementById('rag-query').value;
      const res = await fetch('/rag/search', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ query: q, top_k: 3 })
      });
      const data = await res.json();
      const box = document.getElementById('rag-results');
      if (!data.citations || !data.citations.length) {
        box.innerHTML = '<p class="muted">No matching policy documents.</p>';
      } else {
        box.innerHTML = data.citations.map(c => `
          <div style="border:1px solid var(--border);border-left:4px solid var(--gold);border-radius:6px;padding:8px 10px;margin-bottom:8px;background:#fff;font-size:12.5px;">
            <strong>[${escapeHtml(c.doc_id)}] ${escapeHtml(c.title)}</strong>
            <span class="pill edit">authority=${escapeHtml(c.authority)}</span>
            <span class="pill ok">effective=${escapeHtml(c.effective_date)}</span>
            <span class="mono muted">score=${escapeHtml(c.score)}</span>
            <div style="margin-top:4px;">${escapeHtml(c.excerpt)}</div>
          </div>
        `).join('');
      }
      await refreshInspector();
    }

    async function callMcpList() {
      const res = await fetch('/mcp', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ jsonrpc: '2.0', id: 'ui-1', method: 'tools/list', params: {} })
      });
      const data = await res.json();
      document.getElementById('mcp-output').textContent = JSON.stringify(data, null, 2);
      await refreshInspector();
    }

    function statusPill(st) {
      const cls = st === 'ok' ? 'ok' : st === 'err' ? 'err' : st === 'edit' ? 'edit' : 'wait';
      return `<span class="pill ${cls}">${escapeHtml(st)}</span>`;
    }

    async function refreshInspector() {
      try {
        const res = await fetch('/inspector');
        const data = await res.json();
        document.getElementById('status-pill').textContent = 'Healthy · ' + new Date().toLocaleTimeString();
        const c = data.counts;
        document.getElementById('kpis').innerHTML = [
          ['Policies Indexed', c.policies_indexed],
          ['RAG Searches', c.rag_searches],
          ['MCP Calls', c.mcp_calls],
          ['Calendar Events', c.calendar_events],
          ['Weather / FX Calls', (c.weather_calls || 0) + ' / ' + (c.fx_calls || 0)],
        ].map(([k, v]) => `<div class="kpi"><div class="kpi-label">${escapeHtml(k)}</div><div class="kpi-val">${escapeHtml(v)}</div></div>`).join('');

        document.getElementById('cal-body').innerHTML = data.calendar_events.length
          ? data.calendar_events.map(ev => `<tr>
              <td class="mono">${escapeHtml(ev.event_id)}</td>
              <td>${escapeHtml(ev.title)}</td>
              <td class="mono">${escapeHtml(ev.start_date)}..${escapeHtml(ev.end_date)}</td>
              <td class="mono">${escapeHtml(ev.receipt_code || '-')}</td>
            </tr>`).join('')
          : '<tr><td colspan="4" class="muted">No calendar events yet. Confirm a booking on Coordinator (:8000).</td></tr>';

        document.getElementById('policies-body').innerHTML = data.policies.map(p => `<tr>
          <td class="mono">${escapeHtml(p.doc_id)}</td>
          <td><strong>${escapeHtml(p.title)}</strong><div class="muted">${escapeHtml(p.body)}</div></td>
          <td class="mono">${escapeHtml(p.authority)}</td>
          <td class="mono">${escapeHtml(p.effective_date)}</td>
        </tr>`).join('');

        document.getElementById('events-body').innerHTML = data.recent_events.length
          ? data.recent_events.map(e => `<tr>
              <td>${statusPill(e.status)} <span class="mono">${escapeHtml(e.kind)}</span></td>
              <td>${escapeHtml(e.detail)}</td>
              <td class="mono muted">${escapeHtml(e.timestamp.slice(11, 19))}</td>
            </tr>`).join('')
          : '<tr><td colspan="3" class="muted">Waiting for requests...</td></tr>';
      } catch (err) {
        document.getElementById('status-pill').textContent = 'Inspector error';
      }
    }
    """
    return HTMLResponse(
        render_service_console(
            title="Guide, Policy RAG, Weather & MCP Microservice",
            subtitle="TF-IDF policy RAG with authority conflict resolution, Open-Meteo/Frankfurter tools, and MCP JSON-RPC 2.0",
            service_name=SERVICE_NAME,
            port=8003,
            pillar_badge="Pillar 2 & 3 · RAG, MCP & Containment",
            body_html=body,
            script_js=script,
        )
    )
