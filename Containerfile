# --- Stage 1: Build ---
# Start from the Python image so we have a shell and Python
FROM python:3.12-slim AS build

# Copy the uv binary from the uv image context
# (This works perfectly with your --build-context CLI flags)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /build

# Configure uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV UV_COMPILE_BYTECODE=1

# Copy and sync dependencies
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy source and install project
COPY . .
RUN uv sync --frozen --no-dev

# --- Stage 2: Runtime ---
FROM python:3.12-slim AS runtime
WORKDIR /app

COPY --from=build /opt/venv /opt/venv
COPY src/ /app/src/

ENV PATH="/opt/venv/bin:$PATH"
EXPOSE 5001

CMD ["bridge"]
