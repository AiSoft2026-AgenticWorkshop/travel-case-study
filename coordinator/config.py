"""Centralized environment settings loaded via `pydantic-settings` from `.env`."""

from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    log_level: str = "INFO"

    # LLM & Smart Model Routing
    llm_provider: str = "mock"  # mock | gemini | openai
    gemini_api_key: str = ""
    openai_api_key: str = ""
    openai_base_url: str = ""
    fast_model: str = "gemini-2.5-flash"
    reasoning_model: str = "gemini-2.5-pro"

    # Microservice isolation mode
    service_mode: str = "local"  # local | http
    flight_service_url: str = "http://flight-service:8001"
    hotel_service_url: str = "http://hotel-service:8002"
    guide_weather_service_url: str = "http://guide-weather-service:8003"

    # Persistence & Caching
    redis_url: str = "redis://localhost:6379/0"
    checkpoint_db_path: str = "./data/checkpoints.db"
    data_dir: str = "./data"

    # Observability
    otel_exporter_otlp_endpoint: str = ""
    jaeger_ui_url: str = "http://localhost:16686"

    # Fault Tolerance & Guardrails
    default_budget_cap_usd: float = 600.0
    max_context_tokens: int = 2000
    graph_recursion_limit: int = 25
    max_retries: int = 2
    request_timeout_seconds: float = 4.0

    def ensure_dirs(self) -> None:
        Path(self.data_dir).mkdir(parents=True, exist_ok=True)
        Path(self.checkpoint_db_path).parent.mkdir(parents=True, exist_ok=True)


settings = Settings()
