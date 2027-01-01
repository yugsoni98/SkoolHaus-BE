.PHONY: up down migrate revision test lint fmt audit shell seed run worker beat

up:            ## Start Postgres, Redis, API and worker in Docker
	docker compose up -d --build

down:
	docker compose down

run:           ## Run the API locally (needs Postgres and Redis running)
	uv run uvicorn app.main:app --reload

worker:        ## Run a Celery worker locally (start one beat beside it with make beat)
	uv run celery -A app.core.workers.celery_app:celery_app worker -Q default,messages,documents,finance -l info

beat:          ## The one clock for timed jobs; never run two
	uv run celery -A app.core.workers.celery_app:celery_app beat -l info -s .celerybeat-schedule

migrate:
	uv run alembic upgrade head

revision:
	uv run alembic revision --autogenerate -m "$(m)"

seed:
	uv run python -m app.cli seed

test:
	uv run pytest --cov --cov-report=term-missing

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy app

fmt:
	uv run ruff format .
	uv run ruff check --fix .

audit:
	uv run pip-audit

shell:
	uv run python -i -c "from app.main import app"
