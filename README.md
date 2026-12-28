# EduCore: ClassHive backend

Multi-tenant school ERP API for Indian schools (FastAPI, PostgreSQL with row-level security, Redis, Celery).
Design: see the "ClassHive system design" and "ClassHive B0 foundation spec" docs.

## Quick start (Docker)

```bash
cp .env.example .env
make up          # Postgres 17, Redis, API on :8000, worker
make seed        # two sample organisations
```

## Quick start (local virtual environment)

Needs Python 3.12, [uv](https://docs.astral.sh/uv/), PostgreSQL 16+ and Redis 7.

```bash
uv sync                          # creates .venv with exact locked versions
cp .env.example .env
psql -U postgres -c "CREATE DATABASE classhive" && psql -U postgres -d classhive -f docker/postgres-init.sql
make migrate && make seed
make run                         # API on http://localhost:8000/docs
make worker                      # in a second terminal
make test
```
