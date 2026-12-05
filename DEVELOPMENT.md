# Development

## Requirements

| Tool | Version |
| --- | --- |
| Python | ≥ 3.12 |
| [uv](https://docs.astral.sh/uv) | latest |
| [pre-commit](https://pre-commit.com) | latest |
| [git-cliff](https://git-cliff.org) | latest (release workflow only) |

## Setup

```bash
# Clone
git clone https://github.com/mbi-ai-dev/academic-ai-bridge.git
cd academic-ai-bridge

# Create virtual environment and install all dependencies
uv sync

# Install pre-commit hooks
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg
```

## Running locally

```bash
# Configure AAI_BRIDGE_CLIENT_ID / AAI_BRIDGE_CLIENT_SECRET, then start the server
uv run bridge
```

The server listens on `0.0.0.0:8000`.

## Running with a container

```bash
# Build
buildah build --file Containerfile -t ghcr.io/mbi-ai-dev/academic-ai-bridge .
# or: docker build --file Containerfile -t ghcr.io/mbi-ai-dev/academic-ai-bridge .

# Run
podman run --rm --env-file .env -p 8000:8000 ghcr.io/mbi-ai-dev/academic-ai-bridge
```

Pre-built images for linux/amd64 and linux/arm64 are published to `ghcr.io/mbi-ai-dev/academic-ai-bridge` by GitHub Actions (`.github/workflows/ci.yml`) on every push to `main` and on every version tag.

Create `.env` from `env.example` and set the deployment credentials before running the container. Keep `.env` out of version control.

To check an upstream API contract against its fixture, set the profile credentials and run `uv run python scripts/probe_upstream.py`. Review changes before recording new fixtures with `--record`. The University of Vienna profile can be probed when its endpoint and credentials are available.

## Configuration

The deployment holds its upstream Academic AI credentials in environment variables. Callers never supply these credentials. Configure one profile per deployment:

| Variable | Default | Description |
| --- | --- | --- |
| `AAI_BRIDGE_PROFILE` | `oeaw` | Packaged upstream profile (`oeaw` or `univie`) |
| `AAI_BRIDGE_BASE_URL` | Profile URL | Optional upstream override |
| `AAI_BRIDGE_TARGET_URL` | Profile chat endpoint | Optional chat endpoint override |
| `AAI_BRIDGE_MODELS_URL` | Profile model endpoint | Optional models endpoint override |
| `AAI_BRIDGE_CLIENT_ID` | *(required)* | Upstream client ID |
| `AAI_BRIDGE_CLIENT_SECRET` | *(required)* | Upstream client secret |
| `AAI_BRIDGE_API_KEY` | *(unset)* | Optional gateway bearer token |
| `AAI_BRIDGE_MAX_COMPLETION_TOKENS` | *(unset)* | Default token limit, overridden by a client's value |

The application listens on `0.0.0.0:8000`. Endpoint URLs can also be overridden with `AAI_BRIDGE_TARGET_URL` and `AAI_BRIDGE_MODELS_URL`.

## Code quality

```bash
# Install dev dependencies (pytest, ruff, mypy, …)
uv sync

# Lint
uv run ruff check .
uv run ruff format --check .

# Type-check
uv run mypy src/

# Run tests
uv run pytest
```

## Commit style

This project uses [Conventional Commits](https://www.conventionalcommits.org/):

| Prefix | Effect on next version |
| --- | --- |
| `feat!:` / `BREAKING CHANGE` | major bump |
| `feat:` | minor bump |
| `fix:`, `chore:`, `docs:`, etc. | patch bump |

## Deployment (Podman Quadlet)

The `quadlet/` directory contains a Podman Quadlet unit for running the bridge as a **rootless systemd service**.

### Install

```bash
mkdir -p ~/.config/containers/systemd/
cp quadlet/aai-bridge.container ~/.config/containers/systemd/
systemctl --user daemon-reload
systemctl --user start aai-bridge.service
```

### Useful commands

```bash
systemctl --user status aai-bridge.service
journalctl --user -u aai-bridge.service -f
systemctl --user restart aai-bridge.service
```

The container binds to `127.0.0.1:8000` only — it is not reachable from the outside directly. Point your Cloudflare Tunnel at `http://localhost:8000`.

### Enable on boot (optional)

```bash
# Enable linger so the user service survives logout
loginctl enable-linger "$USER"
systemctl --user enable aai-bridge.service
```

## Releasing

> **Prerequisites:** `git-cliff` and `uv` must be installed and in `PATH`.

```bash
# Auto-detect bump type from commits since last tag
./scripts/release.sh

# Or specify explicitly
./scripts/release.sh --minor
./scripts/release.sh --patch
./scripts/release.sh 1.2.3   # exact version
```

The script will:

1. Derive (or validate) the next semver version.
2. Bump `version` in `pyproject.toml`.
3. Regenerate `uv.lock`.
4. Regenerate `CHANGELOG.md` with `git-cliff`.
5. Create a `chore(release): vX.Y.Z` commit.
6. Tag `vX.Y.Z` and push branch + tag atomically.

CI will then build the container image, publish the Python package to the GitLab package registry, and create a GitLab release with auto-generated release notes.

## Changelog

See [CHANGELOG.md](CHANGELOG.md).
