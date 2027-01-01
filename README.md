# SkoolHaus backend

Multi-tenant school ERP API for Indian schools (FastAPI, PostgreSQL with row-level security, Redis, Celery).
Design: see the "SkoolHaus system design" and "B0 foundation spec" docs.

## Quick start (Docker)

```bash
cp .env.example .env
make up          # Postgres 17, Redis, API on :8000, worker
make seed        # two sample organisations
```

## The whole system in Docker (API, worker, beat, backups and web app)

With the frontend repo checked out next to this one as `SkoolHaus-FE` (or `WEB_DIR` pointing
at it, for example `WEB_DIR=../my-web-folder`):

```bash
docker compose -f docker-compose.full.yml up --build
```

Open http://localhost:8080. Migrations run first, then the API, the worker and the web app,
which passes `/api` to the API so both share one address. The passwords in that file are
local ones; a real server needs `APP_ENV=production`, a real `SECRET_KEY`, a JWT key,
`IDENTITY_ENCRYPTION_KEY` and `TOTP_ENCRYPTION_KEY` (each its own secret; to rotate one,
put the new key first and keep the old one after a comma) and its own database passwords.
`IDENTITY_ENCRYPTION_KEY` encrypts Aadhaar, PEN and APAAR ID and makes the keyed index that
finds a pupil by PEN or APAAR ID; a record moves to the new key when it is saved again, so
keep the old key until every record has been.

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

### Running it for real

Besides `APP_ENV=production`, `SECRET_KEY`, the JWT key and database passwords, a live
system needs these (it refuses to start without the first two):

| What | Settings | Where it comes from |
| --- | --- | --- |
| Sign-in codes | `OTP_SENDER=live` (or `disabled`); email: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS`; SMS: `SMS_PROVIDER` (`msg91` or `http`), `SMS_AUTH_HEADER`, `SMS_AUTH_VALUE`, `SMS_SENDER_ID`, `SMS_TEMPLATE_ID`, `SMS_DLT_TEMPLATE_ID`, `SMS_OTP_TEXT`, and for `http` `SMS_API_URL` and `SMS_BODY_TEMPLATE` | An SMTP service (SES, SendGrid, Zoho); an SMS gateway with a DLT-registered sender id and OTP template. `SMS_OTP_TEXT` must match the registered template word for word |
| The client's address | `FORWARDED_ALLOW_IPS` (the proxy network; `*` is refused) | The network nginx and any load balancer sit in; the compose file sets its own network |
| Error tracking | `SENTRY_DSN` | A Sentry project |
| Metrics | `METRICS_TOKEN` and/or `METRICS_ALLOW_IPS` | Your Prometheus scraper; `/metrics` is hidden without them |
| Files | `FILES_BACKEND=s3`, `FILES_S3_BUCKET`, `FILES_S3_ENDPOINT_URL`, `FILES_S3_REGION`, `FILES_S3_ACCESS_KEY_ID`, `FILES_S3_SECRET_ACCESS_KEY`, `FILES_S3_PREFIX`, `FILES_S3_SSE` | An S3-compatible bucket with versioning on; needed for more than one API server |
| Backups | `BACKUP_S3_BUCKET` and the other `BACKUP_*` settings | See [docs/backups.md](docs/backups.md) |

Run exactly one `beat` service (the clock for nightly jobs); `worker` can be scaled.

## Checks on GitHub

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main` and `dev`:
lint, format and types; the tests against Postgres and Redis with a coverage floor
(set in `pyproject.toml`, now 70%); a dependency audit; and the Docker image build. The
tests include one that every table with an `org_id` has forced row-level security and
one that every route has a permission guard. `codeql.yml` and `secrets.yml` (gitleaks)
scan the code and every commit; Dependabot (`.github/dependabot.yml`) opens update pull
requests each week.

## Quick start (local virtual environment)

Needs Python 3.12, [uv](https://docs.astral.sh/uv/), PostgreSQL 16+ and Redis 7.

```bash
uv sync                          # creates .venv with exact locked versions
cp .env.example .env
psql -U postgres -c "CREATE DATABASE skoolhaus" && psql -U postgres -d skoolhaus -f docker/postgres-init.sql
make migrate && make seed
make run                         # API on http://localhost:8000/docs
make worker                      # in a second terminal
make test
```

A database made before the rename to SkoolHaus still works: run
`psql -U postgres -d postgres -f docker/rename-old-names.sql` once and it takes the new names,
keeping every row. Docker Compose does this by itself on each start.

## How the code is organised

- `app/core`: shared plumbing. `db` (async engine, mixins, UUIDv7, tenant context, repository),
  `modules` (manifests, registry, per-school switches), `events` (outbox, handlers, dead letters),
  `workers` (Celery), `http` (errors, middleware, dependencies, pagination, health), `logging`.
- `app/modules/<key>`: one folder per module with `manifest.py`, `router.py`, `service.py`,
  `repository.py`, `models.py`, `schemas.py`, `events.py`. Modules talk to each other only through
  services and events, never through each other's tables.
- `migrations`: Alembic, run as `skoolhaus_owner`. Every tenant table gets `enable_tenant_rls()`.

## Tenant isolation

The API and workers connect as `skoolhaus_app`, which cannot bypass row-level security. Each
transaction sets `app.org_id` locally; with no tenant set, tenant tables return no rows. In B0 the
tenant comes from the `X-Dev-Org-Id` header, accepted only when `APP_ENV` is local or test and
`DEV_TENANT_HEADER=true`. B1 replaces it with signed-in sessions.

Because the policies are forced, even `skoolhaus_owner` sees no tenant rows without a tenant set.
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
| `make test` | Tests on Postgres (needs database `skoolhaus_test`, see CI for setup) |
| `make lint` | ruff and mypy --strict |
| `make audit` | pip-audit on locked dependencies |
| `uv run python -m app.cli create-org --name "..." --school "..."` | Create an organisation |
| `uv run python -m app.cli enable-module --org ID --school ID --module KEY` | Switch a module on |
| `uv run python -m app.cli set-password --login EMAIL` | Local testing: set a staff password and activate the account |
| `uv run python -m app.cli create-operator --email EMAIL --name NAME` | Add a SkoolHaus team member for the console |
