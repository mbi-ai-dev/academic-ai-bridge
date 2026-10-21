# --- Stage 1: Build ---
FROM python:3.12-slim AS build

# Copy the uv binary from the uv image context
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1

# Copy source and build wheel
COPY . .
RUN uv build --wheel --out-dir dist

# Install the built wheel and its dependencies system-wide
RUN uv pip install --system dist/*.whl

# --- Stage 2: Runtime ---
FROM python:3.12-slim AS runtime
WORKDIR /app

# Copy system site-packages (wheel installed with --system) to runtime
COPY --from=build /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=build /usr/local/bin/bridge /usr/local/bin/bridge

EXPOSE 8000

CMD ["bridge"]
