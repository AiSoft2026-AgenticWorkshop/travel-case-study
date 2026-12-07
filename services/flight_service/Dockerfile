# Flight Service ("The Hands") Container — Pillar 3: Isolation
# Learn how Dockerfiles work in: docs/03-isolation-docker.md
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY shared ./shared
COPY services/__init__.py ./services/__init__.py
COPY services/flight_service ./services/flight_service

RUN adduser --disabled-password --gecos "" appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8001
CMD ["uvicorn", "services.flight_service.main:app", "--host", "0.0.0.0", "--port", "8001"]
