"""Standalone Policy RAG (with conflict resolution) + MCP JSON-RPC 2.0 tool-call example.

Run directly from repo root (uses in-process MCP app by default, or pass --mcp-url http://localhost:8003/mcp):
    .venv/bin/python scripts/live_examples/04_rag_and_mcp_direct.py
    .venv/bin/python scripts/live_examples/04_rag_and_mcp_direct.py --phoenix
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Run TF-IDF Policy RAG and MCP JSON-RPC tools/list + calendar.create_event.")
    parser.add_argument(
        "--query",
        default="Anatolia Sky carry-on baggage fee 2026 cancellation credit",
        help="Policy search query.",
    )
    parser.add_argument("--mcp-url", default="", help="Optional running guide-weather-service /mcp URL.")
    parser.add_argument("--phoenix", action="store_true", help="Export OTel/OpenInference spans to local Phoenix.")
    args = parser.parse_args()

    if args.phoenix and not os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip():
        os.environ["PHOENIX_COLLECTOR_ENDPOINT"] = "http://localhost:6006/v1/traces"

    from services.guide_weather_service.main import app as mcp_app
    from services.guide_weather_service.rag import LocalPolicyRAG
    from shared.telemetry import get_tracer, inject_trace_headers, setup_telemetry, tag_span

    provider = setup_telemetry("live-example-rag-mcp")
    tracer = get_tracer("live_example.rag_mcp", service_name="live-example-rag-mcp")
    session_id = "live-ex-rag-mcp"

    print("=== 4. Policy RAG (Conflict Resolution) + MCP JSON-RPC 2.0 Tool Call ===")

    with tracer.start_as_current_span("live_example.rag_and_mcp") as root_span:
        tag_span(
            root_span,
            kind="AGENT",
            tags=["live-example", "rag", "mcp"],
            session_id=session_id,
            input_value=args.query,
        )

        # 1. Policy RAG
        with tracer.start_as_current_span("rag.policy_search") as rag_span:
            tag_span(
                rag_span,
                kind="RETRIEVER",
                tags=["live-example", "pillar-2:rag", "tf-idf", "conflict-resolution"],
                session_id=session_id,
                input_value=args.query,
            )
            rag = LocalPolicyRAG(ROOT / "data" / "policies")
            citations = rag.search(args.query, top_k=3)
            for idx, c in enumerate(citations):
                rag_span.set_attribute(f"retrieval.documents.{idx}.document.id", c.doc_id)
                rag_span.set_attribute(f"retrieval.documents.{idx}.document.content", c.excerpt[:500])
                rag_span.set_attribute(f"retrieval.documents.{idx}.document.score", c.score)
            tag_span(
                rag_span,
                kind="RETRIEVER",
                tags=["live-example", "pillar-2:rag", "tf-idf", "conflict-resolution"],
                session_id=session_id,
                output_value=[c.doc_id for c in citations],
            )

        print(f"\n[1/2 RAG] Query: {args.query!r}")
        for c in citations:
            print(f"  - [{c.doc_id}] ({c.authority}, {c.effective_date}, score={c.score}) {c.title}")
            print(f"    {c.excerpt[:160]}...")

        # 2. MCP JSON-RPC 2.0 (tools/list + calendar.create_event)
        def _post_mcp(payload: dict) -> dict:
            headers = inject_trace_headers({"x-trip-run-id": session_id})
            if args.mcp_url:
                resp = httpx.post(args.mcp_url, json=payload, headers=headers, timeout=10.0)
                resp.raise_for_status()
                return resp.json()
            client = TestClient(mcp_app)
            resp = client.post("/mcp", json=payload, headers=headers)
            resp.raise_for_status()
            return resp.json()

        with tracer.start_as_current_span("mcp.tools_list") as list_span:
            tag_span(
                list_span,
                kind="TOOL",
                tags=["live-example", "mcp-json-rpc", "tools/list"],
                session_id=session_id,
                input_value={"method": "tools/list"},
            )
            tools_res = _post_mcp({"jsonrpc": "2.0", "id": "1", "method": "tools/list", "params": {}})
            tag_span(
                list_span,
                kind="TOOL",
                tags=["live-example", "mcp-json-rpc", "tools/list"],
                session_id=session_id,
                output_value=tools_res,
            )

        with tracer.start_as_current_span("mcp.calendar_create_event") as call_span:
            call_payload = {
                "jsonrpc": "2.0",
                "id": "2",
                "method": "tools/call",
                "params": {
                    "name": "calendar.create_event",
                    "arguments": {
                        "run_id": session_id,
                        "title": "Istanbul Live Demo Trip",
                        "start_date": "2026-06-01",
                        "end_date": "2026-06-04",
                        "receipt_code": "RCPT-DEMO-01",
                    },
                },
            }
            tag_span(
                call_span,
                kind="TOOL",
                tags=["live-example", "mcp-json-rpc", "calendar.create_event"],
                session_id=session_id,
                input_value=call_payload,
            )
            cal_res = _post_mcp(call_payload)
            tag_span(
                call_span,
                kind="TOOL",
                tags=["live-example", "mcp-json-rpc", "calendar.create_event"],
                session_id=session_id,
                output_value=cal_res,
            )

        tag_span(
            root_span,
            kind="AGENT",
            tags=["live-example", "rag", "mcp"],
            session_id=session_id,
            output_value={"citations": [c.doc_id for c in citations], "calendar_event": cal_res.get("result")},
        )

    print("\n[2/2 MCP] tools/list:")
    print(json.dumps(tools_res["result"]["tools"], indent=2))
    print("\n[2/2 MCP] calendar.create_event:")
    print(json.dumps(cal_res["result"], indent=2))

    if args.phoenix:
        provider.force_flush()
        print("\nExported OpenInference spans (AGENT + RETRIEVER + 2x TOOL) to Phoenix http://localhost:6006")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
