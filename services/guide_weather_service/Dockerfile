# Guide, Policy RAG, Weather & MCP Service Container — Pillar 3: Isolation
# Learn how Dockerfiles work in: docs/03-isolation-docker.md
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY shared ./shared
COPY data/policies ./data/policies
COPY services/__init__.py ./services/__init__.py
COPY services/guide_weather_service ./services/guide_weather_service

RUN adduser --disabled-password --gecos "" appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8003
CMD ["uvicorn", "services.guide_weather_service.main:app", "--host", "0.0.0.0", "--port", "8003"]
