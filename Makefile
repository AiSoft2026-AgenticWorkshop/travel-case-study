.PHONY: install test run cli docker-up docker-down docker-logs

install:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements.txt

test:
	.venv/bin/pytest -v tests/

run:
	.venv/bin/uvicorn coordinator.main:app --reload --port 8000

cli:
	.venv/bin/python scripts/demo_cli.py --scenario disruption-15

docker-up:
	docker compose up -d --build

docker-down:
	docker compose down -v

docker-logs:
	docker compose logs -f
