# --- Stage 1: Build ---
FROM ghcr.io/astral-sh/uv:latest AS build

WORKDIR /build

# 1. Install dependencies into a specific, visible path
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV UV_COMPILE_BYTECODE=1

# 2. Copy only requirements to leverage Docker layer caching
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# 3. Copy source and install the project stub ('bridge')
COPY . .
RUN uv sync --frozen --no-dev

# --- Stage 2: Runtime ---
FROM python:3.11-slim AS runtime

WORKDIR /app

# 4. Copy the entire visible venv
COPY --from=build /opt/venv /opt/venv

# 5. Copy the source code (required for the module-based entry point)
COPY src/ /app/src/

# 6. Put the venv binaries at the front of the PATH
ENV PATH="/opt/venv/bin:$PATH"

# 7. Environment defaults for the bridge
ENV ACADEMIC_BRIDGE_TARGET_URL=https://ca-backend-oeawai-prod.mangoisland-0cb63bf1.swedencentral.azurecontainerapps.io/api/v1/llm/chat

EXPOSE 5001

# Since /opt/venv/bin is in PATH, 'bridge' is found immediately
CMD ["bridge"]
