# Build stage: Python 3.15.3-trixie
FROM docker.io/library/python:3.15.3-trixie@sha256:75ff2c421ef26d5a83ea3bfa5296d8fb66942745325809744f930547dc74067d AS build-python

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

# Install uv.
COPY --from=ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 /uv /uvx /bin/

WORKDIR /app

# Dependencies first, so this layer is cached until the lockfile changes.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache \
    uv sync --locked --no-dev --no-install-project

# Then the project itself, installed (not editable) into the same virtualenv.
COPY caldav_mcp/ caldav_mcp/
RUN --mount=type=cache,target=/root/.cache \
    uv sync --locked --no-dev --no-editable

# Runtime stage: Python 3.15.3-slim-trixie
FROM docker.io/library/python:3.15.3-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f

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
