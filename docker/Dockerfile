# SkoolHaus API. Two stages: dependencies are built with uv, then copied into a
# slim image that runs as a non-root user.
#
#   docker build -f docker/Dockerfile -t skoolhaus-api .
#
# The same image runs the API (default command), the background worker and migrations; see
# docker-compose.full.yml.

FROM python:3.15-slim AS build
RUN pip install --no-cache-dir uv==0.11.32
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.15-slim AS runtime
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FILES_DIR=/srv/data/files JWT_KEY_FILE=/srv/data/keys/jwt_ed25519.pem \
    WEB_CONCURRENCY=2
WORKDIR /srv
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /srv/data/files /srv/data/keys /srv/data/beat \
    && chown -R appuser:appuser /srv/data
COPY --from=build /opt/venv /opt/venv
COPY alembic.ini ./
COPY app ./app
COPY migrations ./migrations
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=4).status == 200 else 1)"
# FORWARDED_ALLOW_IPS: the proxies whose X-Forwarded-For is believed (the app checks the
# same list). The timeout matches nginx's 120 s, so a slow request gets an answer from the
# API rather than a 502; longer work runs as a background job.
ENV FORWARDED_ALLOW_IPS=127.0.0.1,::1 GUNICORN_TIMEOUT=120
CMD ["sh", "-c", "exec gunicorn app.main:app -k uvicorn.workers.UvicornWorker -b 0.0.0.0:8000 -w ${WEB_CONCURRENCY} --timeout ${GUNICORN_TIMEOUT} --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS}\" --access-logfile -"]
