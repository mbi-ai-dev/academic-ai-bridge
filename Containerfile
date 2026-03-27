# --- Stage 1: Build ---
# Start from the Python image so we have a shell and Python

# --- Stage 1: Build ---
FROM python:3.12-slim AS build

# Copy the uv binary from the uv image context
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Configure uv to use /app/venv
ENV UV_PROJECT_ENVIRONMENT=/app/venv
ENV UV_COMPILE_BYTECODE=1

# Copy and sync dependencies
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project


# Copy source and build wheel
COPY . .
RUN uv build --wheel --out-dir dist

# Install the built wheel (non-editable)
RUN uv pip install --system dist/*.whl

# --- Stage 2: Runtime ---
FROM python:3.12-slim AS runtime
WORKDIR /app



# Copy only the venv to /app (source code is already in site-packages)
COPY --from=build /app/venv /app/venv

ENV PATH="/app/venv/bin:$PATH"
EXPOSE 5001

CMD ["bridge"]
