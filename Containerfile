FROM python:3.11-slim

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Copy dependency manifests first for layer caching
COPY pyproject.toml uv.lock ./

# Install dependencies into the system Python (no venv needed in a container)
RUN uv sync --frozen --no-dev --no-install-project

# Copy the rest of the source
COPY src/ ./src/

# Install the project itself (editable not needed; use regular install)
RUN uv sync --frozen --no-dev

EXPOSE 5001
CMD ["uv", "run", "bridge"]
