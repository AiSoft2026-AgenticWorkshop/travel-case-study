"""Shared pytest fixtures: isolated temp SQLite checkpoint DB & FastAPI AsyncClient."""

from __future__ import annotations

import os
from pathlib import Path
from typing import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    db_path = tmp_path / "test_checkpoints.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("SERVICE_MODE", "local")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("USE_LIVE_WEATHER", "false")
    monkeypatch.setenv("USE_LIVE_FX", "false")
    monkeypatch.setenv("USE_LIVE_FLIGHTS", "false")
    monkeypatch.setenv("USE_LIVE_HOTELS", "false")
    monkeypatch.setenv("DUFFEL_API_KEY", "")
    monkeypatch.setenv("LITEAPI_API_KEY", "")
    monkeypatch.setenv("CHECKPOINT_DB_PATH", str(db_path))
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    from coordinator.config import settings

    settings.service_mode = "local"
    settings.llm_provider = "mock"
    settings.checkpoint_db_path = str(db_path)
    settings.data_dir = str(data_dir)
    os.environ["DATA_DIR"] = str(data_dir)
    os.environ["USE_LIVE_WEATHER"] = "false"
    os.environ["USE_LIVE_FX"] = "false"

    from coordinator.cache_store import cache_store
    from coordinator.main import app, lifespan

    cache_store._mem_cache.clear()
    cache_store._mem_queues.clear()

    async with lifespan(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
