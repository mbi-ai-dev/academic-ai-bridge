# Development

## Requirements

| Tool | Version |
| --- | --- |
| Python | ≥ 3.11 |
| [uv](https://docs.astral.sh/uv) | latest |
| [pre-commit](https://pre-commit.com) | latest |
| [git-cliff](https://git-cliff.org) | latest (release workflow only) |

## Setup

```bash
# Clone
git clone https://gitlab.cern.ch/mbi-vienna/academic-ai-bridge.git
cd academic-ai-bridge

# Create virtual environment and install all dependencies
uv sync

# Install pre-commit hooks
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg
```

## Running locally

```bash
# No server-side credentials needed — start the server directly
uv run bridge
```

The server listens on `0.0.0.0:5001` by default.

## Running with a container

```bash
# Build
buildah build --file Containerfile -t mbi-academic-ai-bridge .
# or: docker build --file Containerfile -t mbi-academic-ai-bridge .

# Run
podman run --rm -p 5001:5001 mbi-academic-ai-bridge
```

Pre-built images are published to `registry.cern.ch/mbi-vienna/mbi-academic-ai-bridge` on every push to `main` and on every version tag.

## Configuration

The bridge is stateless — it has **no server-side secrets**. Every caller supplies their own university credentials on each request. The only knob available via the environment is the bind address:

| Variable | Default | Description |
| --- | --- | --- |
| `HOST` | `0.0.0.0` | Interface to listen on |
| `PORT` | `5001` | Port to listen on |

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
cp quadlet/mbi-bridge.container ~/.config/containers/systemd/
systemctl --user daemon-reload
systemctl --user start mbi-bridge.service
```

### Useful commands

```bash
systemctl --user status mbi-bridge.service
journalctl --user -u mbi-bridge.service -f
systemctl --user restart mbi-bridge.service
```

The container binds to `127.0.0.1:5001` only — it is not reachable from the outside directly. Point your Cloudflare Tunnel at `http://localhost:5001`.

### Enable on boot (optional)

```bash
# Enable linger so the user service survives logout
loginctl enable-linger "$USER"
systemctl --user enable mbi-bridge.service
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
