# syntax=docker/dockerfile:1.7
#
# One image, three entry points:
#   * Streamlit operator console (default)       -> docker compose up
#   * Interactive CLI agent                      -> docker compose run --rm agent
#   * Bare MCP server over stdio (for any client)-> docker run -i --rm mcp-agent-tools python -m src.server.mcp_server
#
# The MCP server is not a network service: the client spawns it as a
# subprocess and talks JSON-RPC over stdin/stdout *inside* the container.

ARG PYTHON_VERSION=3.11

# --------------------------------------------------------------------------- #
# Stage 1: resolve dependencies with uv and build the SQLite database
# --------------------------------------------------------------------------- #
FROM ghcr.io/astral-sh/uv:python${PYTHON_VERSION}-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Dependencies only (cached layer): reinstalls happen only when the lock changes.
# --no-install-project: the app runs from source via `python -m src...`.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-install-project --no-dev

# Seed the database at build time so the image is self-contained and reproducible.
COPY seed_db.py ./
RUN python seed_db.py

# --------------------------------------------------------------------------- #
# Stage 2: slim runtime (no uv, no build cache, non-root)
# --------------------------------------------------------------------------- #
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

LABEL org.opencontainers.image.title="mcp-agent-tools" \
      org.opencontainers.image.description="MCP server (SQL, weather, calculator) + OpenAI tool-calling agent + Streamlit console"

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # Inside a container the app must listen on all *container* interfaces so the
    # published port works. Host exposure is restricted by the port mapping
    # (127.0.0.1:8501:8501 in compose.yaml), preserving the audit's localhost-only fix (U1).
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_PORT=8501 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    # Print a localhost URL instead of looking up and logging the host's public IP,
    # and skip source-file watching (no live reload in a container).
    STREAMLIT_BROWSER_SERVER_ADDRESS=localhost \
    STREAMLIT_SERVER_FILE_WATCHER_TYPE=none

RUN groupadd --system app \
 && useradd --system --gid app --create-home --home-dir /home/app --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /app/.venv ./.venv
COPY --from=builder /app/data ./data
COPY pyproject.toml uv.lock README.md seed_db.py ./
COPY .streamlit ./.streamlit
COPY src ./src
COPY tests ./tests

# Everything is root-owned and read-only for the app user; the database is
# additionally opened with mode=ro, so it is read-only at three levels.
RUN chmod -R a-w /app/data

USER app

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=3).status == 200 else 1)"]

CMD ["streamlit", "run", "src/ui/app.py"]
