# Production image for the API, the media worker and every dispatch service. No source mounts, no development or test
# dependencies, no simulator, no secrets: configuration arrives as environment variables at run time.
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin flipos
COPY --from=build /opt/venv /opt/venv
COPY migrations /app/migrations
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MIGRATIONS_DIR=/app/migrations \
    APP_ENV=production
WORKDIR /app
USER 10001
EXPOSE 8000
# The API is reachable only from the reverse proxy and the web container, so their forwarded headers are trusted.
CMD ["uvicorn", "flipos_instagram.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", \
     "--forwarded-allow-ips", "*", "--no-access-log", "--timeout-graceful-shutdown", "25"]
