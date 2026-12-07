"""Lightweight, transparent TF-IDF RAG retriever with authority & date conflict resolution.

Instead of hiding retrieval behind an opaque vector library, this beginner-friendly
implementation reads Markdown policy files from `data/policies/*.md`, computes TF-IDF
cosine similarity in pure Python, and resolves conflicting bulletins (such as 2025 vs
2026 baggage rules) by sorting by `authority` and `effective_date`.

Learn more in the educational guide:
  docs/02-explainability.md
"""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from shared.schemas import PolicyCitation

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class LocalPolicyRAG:
    """In-memory TF-IDF retriever over `data/policies/*.md` with authority ranking."""

    def __init__(self, policies_dir: str | Path) -> None:
        self.policies_dir = Path(policies_dir)
        self.docs: list[dict[str, Any]] = []
        self._idf: dict[str, float] = {}
        self._load_documents()

    def _load_documents(self) -> None:
        self.docs.clear()
        if not self.policies_dir.exists():
            return
        for path in sorted(self.policies_dir.glob("*.md")):
            if path.name.upper() == "README.MD":
                continue
            raw = path.read_text(encoding="utf-8").strip()
            parts = raw.split("\n\n", 1)
            meta: dict[str, str] = {}
            for line in parts[0].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
            body = parts[1].strip() if len(parts) > 1 else raw
            tokens = _tokenize(f"{meta.get('title', '')} {body}")
            self.docs.append(
                {
                    "doc_id": meta.get("doc_id", path.stem),
                    "title": meta.get("title", path.stem),
                    "effective_date": meta.get("effective_date", "2026-01-01"),
                    "authority": int(meta.get("authority", "1")),
                    "body": body,
                    "tf": Counter(tokens),
                    "length": max(len(tokens), 1),
                }
            )

        n_docs = max(len(self.docs), 1)
        df: Counter[str] = Counter()
        for doc in self.docs:
            for term in doc["tf"]:
                df[term] += 1
        self._idf = {
            term: math.log((n_docs + 1) / (freq + 1)) + 1.0
            for term, freq in df.items()
        }

    def search(self, query: str, top_k: int = 3) -> list[PolicyCitation]:
        """Score documents with TF-IDF cosine similarity and resolve conflicts by authority/date."""
        q_tokens = _tokenize(query)
        if not q_tokens or not self.docs:
            return []

        q_tf = Counter(q_tokens)
        q_vec = {t: (cnt / len(q_tokens)) * self._idf.get(t, 1.0) for t, cnt in q_tf.items()}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

        scored: list[tuple[float, int, str, dict[str, Any]]] = []
        for doc in self.docs:
            d_vec = {
                t: (cnt / doc["length"]) * self._idf.get(t, 1.0)
                for t, cnt in doc["tf"].items()
            }
            d_norm = math.sqrt(sum(v * v for v in d_vec.values())) or 1.0
            dot = sum(q_vec[t] * d_vec.get(t, 0.0) for t in q_vec)
            sim = dot / (q_norm * d_norm)
            if sim > 0:
                scored.append((sim, doc["authority"], doc["effective_date"], doc))

        # Rank by coarse relevance bucket + authority + effective_date so newer
        # authoritative bulletins (POL-BAG-2026) supersede legacy ones (POL-BAG-2025).
        scored.sort(key=lambda x: (1 if x[0] >= 0.12 else 0, x[1], x[2], x[0]), reverse=True)
        return [
            PolicyCitation(
                doc_id=doc["doc_id"],
                title=doc["title"],
                effective_date=doc["effective_date"],
                authority=doc["authority"],
                excerpt=doc["body"],
                score=round(sim, 4),
            )
            for sim, _, _, doc in scored[:top_k]
        ]
