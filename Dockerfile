# FlightLens: dashboard + API + scheduler in one process (`flightlens serve`), SQLite on the /app/data volume.
# The web UI is built in a Node stage and served by FastAPI.

FROM node:24.15.0-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.15 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH=/app/.venv/bin:$PATH FLIGHTLENS_HOME=/app PYTHONUNBUFFERED=1 TZ=America/New_York
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
COPY config ./config
COPY --from=web /web/out ./web/out
# Editable install keeps the package next to config/ and web/out, where FlightLens looks for them.
RUN uv sync --frozen --no-dev \
 && useradd --uid 1000 --create-home flightlens && mkdir -p /app/data && chown flightlens:flightlens /app/data
USER flightlens
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
CMD ["flightlens", "serve", "--host", "0.0.0.0", "--port", "8000"]
