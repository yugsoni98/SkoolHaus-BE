# EduCore: SkoolHaus backend (formerly ClassHive)

Multi-tenant school ERP API for Indian schools (FastAPI, PostgreSQL with row-level security, Redis, Celery).
Design: see the "ClassHive system design" and "ClassHive B0 foundation spec" docs.

## Quick start (Docker)

```bash
cp .env.example .env
make up          # Postgres 17, Redis, API on :8000, worker
make seed        # two sample organisations
```

## The whole system in Docker (API, worker and web app)

With the frontend repo checked out next to this one (or `WEB_DIR` pointing at it):

```bash
docker compose -f docker-compose.full.yml up --build
```

Open http://localhost:8080. Migrations run first, then the API, the worker and the web app,
which passes `/api` to the API so both share one address. The passwords in that file are
local ones; a real server needs `APP_ENV=production`, a real `SECRET_KEY`, a JWT key,
`IDENTITY_ENCRYPTION_KEY` and `TOTP_ENCRYPTION_KEY` (each its own secret; to rotate one,
put the new key first and keep the old one after a comma) and its own database passwords.

### Trying it on your own computer

The sample owners are invited, not signed in yet. To sign in as one without the invite
code, give it a password (refused when `APP_ENV=production`):

```bash
docker compose -f docker-compose.full.yml run --rm api python -m app.cli seed
docker compose -f docker-compose.full.yml run --rm api python -m app.cli set-password --login owner@greenvalley.example
```

Owners must use an authenticator app; the app shows the setup (QR code, check, backup
codes) after the first sign-in.

### The SkoolHaus team console

Onboarding schools, adding schools, switching modules, pausing and offboarding are done
by the SkoolHaus team, never from a school's account. Add a team member, then sign in at
http://localhost:8080/ops with the email, password and the authenticator code:

```bash
docker compose -f docker-compose.full.yml run --rm api python -m app.cli create-operator --email you@skoolhaus.example --name "Your name"
```

Every console action is kept in the team's activity log, and each change to an
organisation is also in that organisation's own audit log. In production the console only
answers from the networks in `PLATFORM_OPS_IP_ALLOWLIST`.

## Checks on GitHub

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main` and `dev`:
lint, format and types; the tests against Postgres and Redis with a coverage floor
(set in `pyproject.toml`, now 70%); a dependency audit; and the Docker image build.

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

## How the code is organised

- `app/core`: shared plumbing. `db` (async engine, mixins, UUIDv7, tenant context, repository),
  `modules` (manifests, registry, per-school switches), `events` (outbox, handlers, dead letters),
  `workers` (Celery), `http` (errors, middleware, dependencies, pagination, health), `logging`.
- `app/modules/<key>`: one folder per module with `manifest.py`, `router.py`, `service.py`,
  `repository.py`, `models.py`, `schemas.py`, `events.py`. Modules talk to each other only through
  services and events, never through each other's tables.
- `migrations`: Alembic, run as `classhive_owner`. Every tenant table gets `enable_tenant_rls()`.

## Tenant isolation

The API and workers connect as `classhive_app`, which cannot bypass row-level security. Each
transaction sets `app.org_id` locally; with no tenant set, tenant tables return no rows. In B0 the
tenant comes from the `X-Dev-Org-Id` header, accepted only when `APP_ENV` is local or test and
`DEV_TENANT_HEADER=true`. B1 replaces it with signed-in sessions.

Because the policies are forced, even `classhive_owner` sees no tenant rows without a tenant set.
Use the `postgres` superuser for ad-hoc inspection on your own machine.

## Events

Call `await emit(session, "thing.happened", {"id": ...})` inside the same transaction as the change.
Register handlers with `@on("thing.happened", queue="default")` in a module's `events.py`. The
dispatcher (Celery Beat, every 2 s) claims committed events with `SKIP LOCKED`; each handler runs
once per event (`processed_event`), retries at 5 s, 30 s, 2 min, 10 min, 1 h, then lands in
`dead_letter`. Replay with the `core.replay_dead_letters` task.

## Useful commands

| Command | Does |
| --- | --- |
| `make test` | Tests on Postgres (needs database `classhive_test`, see CI for setup) |
| `make lint` | ruff and mypy --strict |
| `make audit` | pip-audit on locked dependencies |
| `uv run python -m app.cli create-org --name "..." --school "..."` | Create an organisation |
| `uv run python -m app.cli enable-module --org ID --school ID --module KEY` | Switch a module on |
| `uv run python -m app.cli set-password --login EMAIL` | Local testing: set a staff password and activate the account |
| `uv run python -m app.cli create-operator --email EMAIL --name NAME` | Add a SkoolHaus team member for the console |
