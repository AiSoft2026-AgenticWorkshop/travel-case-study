"""Smart Model Routing, Context Pruning & Structured LLM Client (Pillar 4: Scalability).

Demonstrates three production patterns from Chapter 3:
1. Context Pruning: keeps system prompt + compact state summary + latest messages
   within `MAX_CONTEXT_TOKENS` to prevent token bloat and rate-limit crashes.
2. Smart Model Routing: routes simple classification/extraction to the Fast tier
   (e.g., `gemini-2.5-flash` / `gpt-4o-mini`) and complex critique/synthesis to the
   Reasoning tier (e.g., `gemini-2.5-pro` / `gpt-4o`).
3. Structured Validation + Observability: wraps every call in an OpenTelemetry span
   (`llm.call`) recording tokens, cost, latency, and tier.

Learn more in the educational guide:
  docs/04-scalability.md
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Literal, TypeVar

from pydantic import BaseModel

from coordinator.config import settings
from shared.telemetry import get_tracer, tag_span

T = TypeVar("T", bound=BaseModel)
ModelTier = Literal["fast", "reasoning"]
tracer = get_tracer(__name__, service_name="coordinator")
logger = logging.getLogger("coordinator.llm")


def estimate_tokens(text: str) -> int:
    """Beginner-friendly token estimator (~4 chars per token)."""
    return max(1, len(text) // 4)


def prune_context(
    messages: list[dict[str, str]],
    max_tokens: int | None = None,
) -> tuple[list[dict[str, str]], int]:
    """Keep system message + newest turns within `max_tokens`; return (pruned, dropped_tokens)."""
    limit = max_tokens or settings.max_context_tokens
    if not messages:
        return [], 0

    system_msgs = [m for m in messages if m.get("role") == "system"]
    other_msgs = [m for m in messages if m.get("role") != "system"]

    used = sum(estimate_tokens(m.get("content", "")) for m in system_msgs)
    kept_reverse: list[dict[str, str]] = []
    dropped_tokens = 0

    for msg in reversed(other_msgs):
        toks = estimate_tokens(msg.get("content", ""))
        if used + toks <= limit:
            kept_reverse.append(msg)
            used += toks
        else:
            dropped_tokens += toks

    return system_msgs + list(reversed(kept_reverse)), dropped_tokens


class LLMRouter:
    """Unified async router supporting `mock` (zero-key), `gemini`, and `openai` providers."""

    def _select_model(self, tier: ModelTier) -> str:
        if settings.llm_provider == "mock":
            return "mock-fast-v1" if tier == "fast" else "mock-reasoning-v1"
        if settings.llm_provider == "openai":
            if tier == "fast":
                return "gpt-4o-mini" if "gemini" in settings.fast_model else settings.fast_model
            return "gpt-4o" if "gemini" in settings.reasoning_model else settings.reasoning_model
        return settings.fast_model if tier == "fast" else settings.reasoning_model

    async def complete_structured(
        self,
        *,
        run_id: str,
        tier: ModelTier,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        mock_factory: Any,
        messages_history: list[dict[str, str]] | None = None,
    ) -> tuple[T, dict[str, Any]]:
        """Route to fast or reasoning model, prune context, validate Pydantic output, record OTel span."""
        model_name = self._select_model(tier)
        raw_messages = [{"role": "system", "content": system_prompt}]
        if messages_history:
            raw_messages.extend(messages_history)
        raw_messages.append({"role": "user", "content": user_prompt})
        pruned_msgs, dropped_tokens = prune_context(raw_messages)

        t0 = time.perf_counter()
        with tracer.start_as_current_span("llm.call") as span:
            span.set_attribute("trip.run_id", run_id)
            span.set_attribute("llm.provider", settings.llm_provider)
            span.set_attribute("llm.tier", tier)
            span.set_attribute("llm.model", model_name)
            span.set_attribute("context.pruned_tokens", dropped_tokens)

            prompt_text = "\n".join(m["content"] for m in pruned_msgs)
            prompt_tokens = estimate_tokens(prompt_text)

            span.set_attribute("openinference.span.kind", "LLM")
            span.set_attribute("llm.model_name", model_name)
            span.set_attribute("input.value", prompt_text[:2000])
            span.set_attribute("llm.input_messages.0.message.role", "system")
            span.set_attribute("llm.input_messages.0.message.content", system_prompt[:1000])
            span.set_attribute("llm.input_messages.1.message.role", "user")
            span.set_attribute("llm.input_messages.1.message.content", user_prompt[:1000])

            result_obj: T
            used_live = False
            thoughts_text = ""
            fallback_reason = ""
            if settings.llm_provider == "gemini" and settings.gemini_api_key:
                try:
                    result_obj, thoughts_text = await self._call_gemini(model_name, prompt_text, response_model)
                    used_live = True
                except Exception as exc:
                    fallback_reason = str(exc)[:120]
                    span.set_attribute("llm.fallback_reason", fallback_reason)
                    result_obj = response_model.model_validate(mock_factory())
            elif settings.llm_provider == "openai" and settings.openai_api_key:
                try:
                    result_obj = await self._call_openai(model_name, pruned_msgs, response_model)
                    used_live = True
                except Exception as exc:
                    fallback_reason = str(exc)[:120]
                    span.set_attribute("llm.fallback_reason", fallback_reason)
                    result_obj = response_model.model_validate(mock_factory())
            else:
                result_obj = response_model.model_validate(mock_factory())

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            result_json = result_obj.model_dump_json()
            completion_tokens = estimate_tokens(result_json)
            rate = 0.00015 if tier == "fast" else 0.0025
            cost_usd = round(((prompt_tokens + completion_tokens) / 1000.0) * rate, 6)

            span.set_attribute("llm.used_live", used_live)
            tag_span(
                span,
                kind="LLM",
                tags=[
                    "llm",
                    tier,
                    settings.llm_provider,
                    "live" if used_live else "fallback-or-mock",
                    "thinking" if thoughts_text else "standard",
                ],
                session_id=run_id,
            )
            if thoughts_text:
                span.set_attribute("llm.thoughts", thoughts_text[:2000])
            span.set_attribute("llm.prompt_tokens", prompt_tokens)
            span.set_attribute("llm.completion_tokens", completion_tokens)
            span.set_attribute("llm.token_count.prompt", prompt_tokens)
            span.set_attribute("llm.token_count.completion", completion_tokens)
            span.set_attribute("llm.token_count.total", prompt_tokens + completion_tokens)
            span.set_attribute("output.value", result_json[:2000])
            span.set_attribute("llm.output_messages.0.message.role", "assistant")
            span.set_attribute("llm.output_messages.0.message.content", result_json[:2000])
            span.set_attribute("llm.cost_usd", cost_usd)
            span.set_attribute("llm.latency_ms", latency_ms)

            extra_note = (
                f" thought={thoughts_text[:120]!r}"
                if thoughts_text
                else (f" fallback={fallback_reason!r}" if fallback_reason else "")
            )
            logger.info(
                "[llm] tier=%s model=%s live=%s latency=%.1fms%s",
                tier,
                model_name,
                used_live,
                latency_ms,
                extra_note,
            )

            usage = {
                "tier": tier,
                "provider": settings.llm_provider,
                "model": model_name,
                "used_live": used_live,
                "thoughts": thoughts_text[:500],
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "pruned_tokens": dropped_tokens,
                "cost_usd": cost_usd,
                "latency_ms": latency_ms,
            }
            return result_obj, usage

    async def _call_gemini(self, model_name: str, prompt_text: str, response_model: type[T]) -> tuple[T, str]:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=settings.gemini_api_key)
        config_kwargs: dict[str, Any] = {
            "response_mime_type": "application/json",
            "response_schema": response_model,
            "temperature": 0.1,
        }
        thinking_cls = getattr(types, "ThinkingConfig", None)
        if thinking_cls is not None:
            config_kwargs["thinking_config"] = thinking_cls(include_thoughts=True)

        try:
            response = await client.aio.models.generate_content(
                model=model_name,
                contents=prompt_text,
                config=types.GenerateContentConfig(**config_kwargs),
            )
        except Exception:
            if "thinking_config" not in config_kwargs:
                raise
            config_kwargs.pop("thinking_config", None)
            response = await client.aio.models.generate_content(
                model=model_name,
                contents=prompt_text,
                config=types.GenerateContentConfig(**config_kwargs),
            )

        thoughts: list[str] = []
        for cand in getattr(response, "candidates", None) or []:
            content = getattr(cand, "content", None)
            for part in getattr(content, "parts", None) or []:
                if getattr(part, "thought", False) and getattr(part, "text", None):
                    thoughts.append(part.text.strip())
        return response_model.model_validate_json(response.text), "\n".join(thoughts)

    async def _call_openai(
        self, model_name: str, messages: list[dict[str, str]], response_model: type[T]
    ) -> T:
        from openai import AsyncOpenAI

        client_kwargs: dict[str, Any] = {"api_key": settings.openai_api_key}
        if settings.openai_base_url:
            client_kwargs["base_url"] = settings.openai_base_url
        client = AsyncOpenAI(**client_kwargs)
        schema_hint = f"Respond ONLY with valid JSON matching schema: {response_model.model_json_schema()}"
        enriched = [{"role": "system", "content": schema_hint}] + messages
        resp = await client.chat.completions.create(
            model=model_name,
            messages=enriched,  # type: ignore[arg-type]
            response_format={"type": "json_object"},
            temperature=0.1,
        )
        content = resp.choices[0].message.content or "{}"
        return response_model.model_validate_json(content)


llm_router = LLMRouter()


def deterministic_extract_brief_fields(request_text: str, budget_cap_usd: float, omit_dest: bool) -> dict[str, Any]:
    """Deterministic helper used by mock mode and fallback validation."""
    lowered = request_text.lower()
    dest: str | None = None
    if not omit_dest:
        for city in ("Istanbul", "Lisbon", "Cappadocia", "Antalya"):
            if city.lower() in lowered:
                dest = city
                break

    days_match = re.search(r"(\d+)\s*[- ]?day", lowered)
    days = int(days_match.group(1)) if days_match else 3
    interests = []
    if "history" in lowered or "museum" in lowered:
        interests.append("history")
    if "food" in lowered or "street" in lowered:
        interests.append("street_food")
    if not interests:
        interests = ["history", "street_food"]

    return {
        "traveler_name": "Leyla Demir",
        "destination": dest,
        "start_date": "2026-05-10",
        "end_date": "2026-05-13",
        "days": days,
        "budget_usd": budget_cap_usd,
        "interests": interests,
        "missing_fields": [] if dest else ["destination"],
    }
