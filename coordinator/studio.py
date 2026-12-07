"""LangGraph Studio entrypoint (`langgraph dev`).

LangGraph's local API server (`langgraph dev`) manages checkpoint persistence and
thread state automatically, so this module exports `graph` compiled with
`checkpointer=None`.

Usage:
  pip install -e ".[studio]"
  langgraph dev
"""

from __future__ import annotations

from dotenv import load_dotenv

load_dotenv()

from coordinator.config import settings
from coordinator.graph import build_travel_graph
from shared.telemetry import setup_telemetry

settings.ensure_dirs()
setup_telemetry("coordinator")

graph = build_travel_graph(checkpointer=None)
