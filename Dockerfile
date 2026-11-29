# garmin-health: sync job, login (terminal or web) and MCP server in one small image.
FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 GARMIN_HEALTH_HOME=/data PATH=/app/.venv/bin:$PATH

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev \
    # a strict umask on the host (e.g. 077) would leave the copied sources unreadable for the app user
    && chmod -R a+rX /app

# Unprivileged user; /data holds the DB, tokens and logs (mount a volume there).
RUN useradd --uid 1000 --create-home app && mkdir -p /data && chown app:app /data
USER app
VOLUME ["/data"]

ENTRYPOINT ["garmin-health"]
CMD ["daemon", "--every", "60"]
