"""Redis Response Cache & P0 Priority Preemption Queue (Pillar 4: Scalability).

When Redis is running (such as inside Docker Compose), reads/writes go to real Redis.
When running locally without Redis, transparently falls back to an in-memory TTL store
so beginners can run the full project with zero external dependencies.

Learn more in the educational guide:
  docs/04-scalability.md
"""

from __future__ import annotations

import json
import time
from typing import Any

import redis.asyncio as aioredis

from coordinator.config import settings

DEFAULT_ROUTINE_QUEUE: list[dict[str, Any]] = [
    {"task_id": "TSK-COMMIT-01", "title": "Verify confirmed hotel hold", "priority": "P1", "status": "completed"},
    {"task_id": "TSK-LOUNGE-02", "title": "Check Bosphorus lounge pass", "priority": "P2", "status": "queued"},
    {"task_id": "TSK-SIGHT-03", "title": "Fetch routine sightseeing tips", "priority": "P3", "status": "queued"},
]


class CacheAndQueueStore:
    """Async Redis cache + priority queue with transparent local memory fallback."""

    def __init__(self, redis_url: str | None = None) -> None:
        self.redis_url = redis_url or settings.redis_url
        self._redis: aioredis.Redis | None = None
        self._backend_mode: str = "memory"
        self._mem_cache: dict[str, tuple[float, str]] = {}
        self._mem_queues: dict[str, list[dict[str, Any]]] = {}

    async def connect(self) -> None:
        try:
            client = aioredis.from_url(self.redis_url, decode_responses=True, socket_connect_timeout=1.5)
            await client.ping()
            self._redis = client
            self._backend_mode = "redis"
        except Exception:
            self._redis = None
            self._backend_mode = "memory-fallback"

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None

    @property
    def backend_mode(self) -> str:
        return self._backend_mode

    async def get_json(self, key: str) -> Any | None:
        if self._redis is not None:
            try:
                raw = await self._redis.get(key)
                return json.loads(raw) if raw else None
            except Exception:
                pass
        entry = self._mem_cache.get(key)
        if not entry:
            return None
        expires_at, raw = entry
        if time.time() > expires_at:
            self._mem_cache.pop(key, None)
            return None
        return json.loads(raw)

    async def set_json(self, key: str, value: Any, ttl_s: int = 120) -> None:
        raw = json.dumps(value)
        if self._redis is not None:
            try:
                await self._redis.setex(key, ttl_s, raw)
                return
            except Exception:
                pass
        self._mem_cache[key] = (time.time() + ttl_s, raw)

    async def get_priority_queue(self, run_id: str) -> list[dict[str, Any]]:
        key = f"queue:{run_id}"
        existing = await self.get_json(key)
        if existing is not None:
            return existing
        initial = [dict(item) for item in DEFAULT_ROUTINE_QUEUE]
        await self.set_json(key, initial, ttl_s=3600)
        return initial

    async def preempt_p0(self, run_id: str, title: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Insert a P0 crisis task ahead of routine P2/P3 tasks."""
        before = await self.get_priority_queue(run_id)
        p0_task = {
            "task_id": f"TSK-DISRUPT-{len(before):02d}",
            "title": title,
            "priority": "P0",
            "status": "preempting",
        }
        # Keep P1 ahead or equal, push P2/P3 behind the new P0 crisis task
        after = [before[0], p0_task] + before[1:]
        await self.set_json(f"queue:{run_id}", after, ttl_s=3600)
        return before, after

    def health_info(self) -> dict[str, Any]:
        return {
            "backend": self._backend_mode,
            "redis_url": self.redis_url if self._backend_mode == "redis" else "in-memory",
            "cached_keys_local": len(self._mem_cache),
        }


cache_store = CacheAndQueueStore()
