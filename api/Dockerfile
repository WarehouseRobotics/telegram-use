# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# base: shared environment with uv and the locked runtime dependencies.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS base

# Bring in the uv binary from the official image.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Resolve and install runtime dependencies first so this layer stays cached
# until pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# Create the unprivileged user shared by every downstream stage so neither
# tests nor the runtime server execute as root.
RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /app /data

# ---------------------------------------------------------------------------
# test: adds dev dependencies and the test suite. Build/run this stage to
# execute the automated tests through Docker (see testing-and-acceptance.md).
# ---------------------------------------------------------------------------
FROM base AS test

# Install the dev dependency group (pytest, httpx) on top of runtime deps.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --group dev

COPY app ./app
COPY tests ./tests

# Run the suite as the unprivileged user, mirroring the runtime stage.
RUN chown -R appuser:appuser /app
USER appuser

# Default command runs the offline test suite; no Telegram account required.
CMD ["pytest"]

# ---------------------------------------------------------------------------
# runtime: lean production image, runtime deps only, unprivileged user.
# ---------------------------------------------------------------------------
FROM base AS runtime

# Application code.
COPY app ./app

# Run as the unprivileged user created in the base stage; /data holds
# file-based sessions.
RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
