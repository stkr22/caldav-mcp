# Build stage: Python 3.15.3-trixie
FROM docker.io/library/python:3.15.3-trixie@sha256:75ff2c421ef26d5a83ea3bfa5296d8fb66942745325809744f930547dc74067d AS build-python

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

# Install uv.
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /uvx /bin/

WORKDIR /app

# Dependencies first, so this layer is cached until the lockfile changes.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache \
    uv sync --locked --no-dev --no-install-project

# Then the project itself, installed (not editable) into the same virtualenv.
# LICENSE is read by the uv_build backend (license-files).
COPY LICENSE ./
COPY src/ src/
RUN --mount=type=cache,target=/root/.cache \
    uv sync --locked --no-dev --no-editable

# Runtime stage: Python 3.15.3-slim-trixie
FROM docker.io/library/python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONUNBUFFERED=1

# Create non-root user
RUN addgroup --system --gid 1001 appuser && adduser --system --uid 1001 --no-create-home --ingroup appuser appuser

WORKDIR /app
COPY --from=build-python /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH"
USER appuser

# Streamable HTTP on 8080 (CALDAV_MCP_PORT); GET /health answers "ok" without a key.
EXPOSE 8080

ENTRYPOINT ["caldav-mcp"]
