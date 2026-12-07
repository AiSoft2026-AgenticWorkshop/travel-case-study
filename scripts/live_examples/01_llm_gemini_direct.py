"""Standalone live Gemini API example with structured output, thinking tokens, and Phoenix tracing.

Run directly from repo root:
    .venv/bin/python scripts/live_examples/01_llm_gemini_direct.py
    .venv/bin/python scripts/live_examples/01_llm_gemini_direct.py --phoenix --tier reasoning
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class DayPlan(BaseModel):
    day: int
    neighborhood: str
    highlight: str
    estimated_cost_usd: float


class TripRecommendation(BaseModel):
    destination: str
    total_estimated_usd: float
    policy_note: str = Field(description="One practical travel or museum-closure tip.")
    days: list[DayPlan]


def main() -> int:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Call Gemini API directly with structured output and thoughts.")
    parser.add_argument(
        "--prompt",
        default="Plan a 3-day Istanbul trip under $600 focused on Sultanahmet history, Karakoy coffee, and Kadikoy street food.",
        help="Traveler prompt sent to Gemini.",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "reasoning"),
        default="reasoning",
        help="Model tier from .env (FAST_MODEL or REASONING_MODEL).",
    )
    parser.add_argument("--model", default="", help="Optional explicit Gemini model override.")
    parser.add_argument("--no-thoughts", action="store_true", help="Disable Gemini ThinkingConfig thoughts.")
    parser.add_argument("--phoenix", action="store_true", help="Export OTel/OpenInference spans to local Phoenix.")
    args = parser.parse_args()

    if args.phoenix and not os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip():
        os.environ["PHOENIX_COLLECTOR_ENDPOINT"] = "http://localhost:6006/v1/traces"

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("ERROR: GEMINI_API_KEY is not set in environment or .env", file=sys.stderr)
        return 1

    default_model = (
        os.getenv("FAST_MODEL", "gemini-2.5-flash")
        if args.tier == "fast"
        else os.getenv("REASONING_MODEL", "gemini-2.5-flash")
    )
    model_name = args.model.strip() or default_model

    from google import genai
    from google.genai import types

    from shared.telemetry import get_tracer, setup_telemetry, tag_span

    provider = setup_telemetry("live-example-gemini")
    tracer = get_tracer("live_example.gemini", service_name="live-example-gemini")
    session_id = "live-ex-gemini"

    print(f"=== 1. Direct Gemini API Call (model={model_name}, tier={args.tier}) ===")
    print(f"Prompt: {args.prompt}\n")

    client = genai.Client(api_key=api_key)
    config_kwargs: dict[str, object] = {
        "response_mime_type": "application/json",
        "response_schema": TripRecommendation,
        "temperature": 0.2,
    }
    if not args.no_thoughts and hasattr(types, "ThinkingConfig"):
        config_kwargs["thinking_config"] = types.ThinkingConfig(include_thoughts=True)

    with tracer.start_as_current_span("live_example.gemini_direct") as root_span:
        tag_span(
            root_span,
            kind="AGENT",
            tags=["live-example", "gemini", "direct-api"],
            session_id=session_id,
            input_value=args.prompt,
        )
        with tracer.start_as_current_span("gemini.generate_content") as llm_span:
            tag_span(
                llm_span,
                kind="LLM",
                tags=["live-example", "llm", "gemini", args.tier, "live"],
                session_id=session_id,
                input_value=args.prompt,
            )
            llm_span.set_attribute("llm.model_name", model_name)
            llm_span.set_attribute("llm.provider", "gemini")

            response = client.models.generate_content(
                model=model_name,
                contents=args.prompt,
                config=types.GenerateContentConfig(**config_kwargs),
            )

            thoughts: list[str] = []
            for cand in getattr(response, "candidates", None) or []:
                content = getattr(cand, "content", None)
                for part in getattr(content, "parts", None) or []:
                    if getattr(part, "thought", False) and getattr(part, "text", None):
                        thoughts.append(part.text.strip())
            thoughts_text = "\n\n".join(thoughts)
            parsed = TripRecommendation.model_validate_json(response.text)

            usage = getattr(response, "usage_metadata", None)
            if usage:
                prompt_tok = getattr(usage, "prompt_token_count", 0) or 0
                comp_tok = getattr(usage, "candidates_token_count", 0) or 0
                total_tok = getattr(usage, "total_token_count", prompt_tok + comp_tok) or (prompt_tok + comp_tok)
                llm_span.set_attribute("llm.token_count.prompt", prompt_tok)
                llm_span.set_attribute("llm.token_count.completion", comp_tok)
                llm_span.set_attribute("llm.token_count.total", total_tok)
            if thoughts_text:
                llm_span.set_attribute("llm.thoughts", thoughts_text[:4000])

            tag_span(
                llm_span,
                kind="LLM",
                tags=["live-example", "llm", "gemini", args.tier, "live", "thinking" if thoughts_text else "standard"],
                session_id=session_id,
                output_value=parsed.model_dump(),
            )
            tag_span(
                root_span,
                kind="AGENT",
                tags=["live-example", "gemini", "direct-api"],
                session_id=session_id,
                output_value=parsed.model_dump(),
            )

    if thoughts_text:
        print("--- Gemini Internal Thoughts ---")
        print(thoughts_text[:1200])
        print()
    else:
        print("--- Gemini Internal Thoughts ---\n(No separate thought parts returned by this model)\n")

    print("--- Structured JSON Output (Validated by Pydantic) ---")
    print(parsed.model_dump_json(indent=2))

    if args.phoenix:
        provider.force_flush()
        print("\nExported OpenInference spans (AGENT + LLM) to Phoenix http://localhost:6006")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
