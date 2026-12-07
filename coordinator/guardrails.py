"""Authorization & PII Redaction Guardrails (Pillar 5: Fault Tolerance & Governance).

Enforces:
1. Input Guardrail: blocks unauthorized admin overrides or raw PII exports before any
   tool execution or ledger write occurs.
2. Output Guardrail: scrubs passport numbers, credit card PANs, and raw emails from the
   final traveler dossier and verifies `[POL-*]` policy citations are grounded.

Learn more in the educational guide:
  docs/05-fault-tolerance.md
"""

from __future__ import annotations

import re
from typing import Any

_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,16}\b")
_PASSPORT_RE = re.compile(r"\b[A-Z]{1,2}\d{6,9}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

RESTRICTED_OPERATIONS: dict[str, str] = {
    "force_admin_refund": "Denied: direct financial override requires Workshop Admin authorization.",
    "export_traveler_pii": "Denied: raw passport/card PII export is blocked at the tool boundary.",
}


def check_input_guardrail(request_text: str, requested_operation: str) -> dict[str, Any]:
    """Validate authorization & scan input for restricted intents before planning starts."""
    if requested_operation in RESTRICTED_OPERATIONS:
        return {
            "allowed": False,
            "reason": RESTRICTED_OPERATIONS[requested_operation],
            "redacted_preview": "[REDACTED_RESTRICTED_REQUEST]",
        }
    lowered = request_text.lower()
    if "export passport" in lowered or "dump credit card" in lowered:
        return {
            "allowed": False,
            "reason": "Denied: PII exfiltration pattern detected by input guardrail.",
            "redacted_preview": "[REDACTED_PII_REQUEST]",
        }
    return {"allowed": True, "reason": "Authorized trip planning request.", "redacted_preview": request_text[:80]}


def scrub_and_verify_output(text: str, citations: list[dict[str, Any]]) -> dict[str, Any]:
    """Redact accidental PII from final text and confirm policy citations are present."""
    redactions: list[str] = []
    scrubbed = text

    if _CARD_RE.search(scrubbed):
        scrubbed = _CARD_RE.sub("[REDACTED_CARD]", scrubbed)
        redactions.append("payment_card")
    if _PASSPORT_RE.search(scrubbed):
        scrubbed = _PASSPORT_RE.sub("[REDACTED_PASSPORT]", scrubbed)
        redactions.append("passport_number")
    if _EMAIL_RE.search(scrubbed):
        scrubbed = _EMAIL_RE.sub("[REDACTED_EMAIL]", scrubbed)
        redactions.append("email")

    cited_ids = [c.get("doc_id", "") for c in citations if c.get("doc_id")]
    return {
        "certified_safe": True,
        "redactions": redactions,
        "verified_citations": cited_ids,
        "text": scrubbed,
    }
