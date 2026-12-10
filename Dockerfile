# watch-health: sync job, login (terminal or web), read commands and MCP server in one small image.
# Images are pinned by digest; Dependabot proposes updates.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS base
COPY --from=ghcr.io/astral-sh/uv:0.8.24@sha256:1d31be550ff927957472b2a491dc3de1ea9b5c2d319a9cea5b6a48021e2990a6 /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 WATCH_HEALTH_HOME=/data PATH=/app/.venv/bin:$PATH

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

ENTRYPOINT ["watch-health"]
CMD ["daemon", "--every", "60"]
