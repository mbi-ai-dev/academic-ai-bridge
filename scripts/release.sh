#!/usr/bin/env bash
# scripts/release.sh — create a new release
#
# Usage:
#   ./scripts/release.sh [--major|--minor|--patch] [version]
#
# If no flag or version is given, the bump type is derived from conventional
# commits since the last tag:
#   feat!: / BREAKING CHANGE  →  major bump
#   feat:                     →  minor bump
#   fix: / other              →  patch bump
#
# Prerequisites (must be in PATH):
#   - git-cliff  https://git-cliff.org
#   - uv         https://docs.astral.sh/uv

set -euo pipefail

BUMP=""
VERSION=""

# ── Parse arguments ───────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --major) BUMP="major" ;;
    --minor) BUMP="minor" ;;
    --patch) BUMP="patch" ;;
    -*) echo "Error: unknown option $1" >&2; exit 1 ;;
    *)  VERSION="$1" ;;
  esac
  shift
done

if [[ -n "$BUMP" && -n "$VERSION" ]]; then
  echo "Error: --${BUMP} and an explicit version are mutually exclusive" >&2
  exit 1
fi

# ── Derive version ────────────────────────────────────────────────────────────
if [[ -z "$VERSION" ]]; then
  LAST_TAG=$(git describe --tags --abbrev=0 2>/dev/null || echo "v0.0.0")
  LAST_VERSION="${LAST_TAG#v}"
  IFS='.' read -r MAJOR MINOR PATCH <<< "$LAST_VERSION"

  # Derive bump type from conventional commits if no flag given
  if [[ -z "$BUMP" ]]; then
    COMMITS=$(git log "${LAST_TAG}..HEAD" --pretty=format:"%s" 2>/dev/null || git log --pretty=format:"%s")
    BUMP="patch"
    while IFS= read -r MSG; do
      if echo "$MSG" | grep -qE '(\!:|BREAKING CHANGE)'; then
        BUMP="major"
        break
      elif echo "$MSG" | grep -qE '^feat(\(.+\))?:'; then
        BUMP="minor"
      fi
    done <<< "$COMMITS"
  fi

  case "$BUMP" in
    major) MAJOR=$((MAJOR + 1)); MINOR=0; PATCH=0 ;;
    minor) MINOR=$((MINOR + 1)); PATCH=0 ;;
    patch) PATCH=$((PATCH + 1)) ;;
  esac

  VERSION="${MAJOR}.${MINOR}.${PATCH}"
  echo "==> Derived next version: $VERSION (${BUMP} bump from ${LAST_TAG})"
fi

# ── Validate ──────────────────────────────────────────────────────────────────
if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Error: version must be plain semver (MAJOR.MINOR.PATCH), got: $VERSION" >&2
  exit 1
fi

# ── Check for uncommitted changes ─────────────────────────────────────────────
if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "Error: there are uncommitted changes. Please commit or stash them before releasing." >&2
  exit 1
fi

TAG="v${VERSION}"

if git rev-parse "$TAG" &>/dev/null; then
  echo "Error: tag $TAG already exists" >&2
  exit 1
fi

LAST_TAG=$(git describe --tags --abbrev=0 2>/dev/null || echo "")

# ── Confirm ───────────────────────────────────────────────────────────────────
echo ""
echo "  Version : $TAG"
echo "  Branch  : $(git rev-parse --abbrev-ref HEAD)"
echo "  Commits : $(git log "${LAST_TAG:-HEAD}..HEAD" --oneline 2>/dev/null | wc -l | tr -d ' ') since last tag"
echo ""
read -r -p "Release $TAG? [y/N] " CONFIRM
if [[ ! "$CONFIRM" =~ ^[yY]$ ]]; then
  echo "Aborted." >&2
  exit 1
fi

echo "==> Releasing $TAG"

# ── Bump version in pyproject.toml ───────────────────────────────────────────
sed -i.bak "s/^version = \".*\"/version = \"${VERSION}\"/" pyproject.toml
rm pyproject.toml.bak

# Sync uv lockfile
uv lock

# ── Generate CHANGELOG.md ─────────────────────────────────────────────────────
echo "==> Generating CHANGELOG.md with git-cliff"
git-cliff --config .git-cliff/cliff.toml --tag "$TAG" --output CHANGELOG.md
# Trim trailing blank lines (leave exactly one newline at EOF)
perl -i -0pe 's/\n+$/\n/' CHANGELOG.md

# ── Commit ────────────────────────────────────────────────────────────────────
git add pyproject.toml uv.lock CHANGELOG.md
git commit -m "chore(release): $TAG"

# ── Tag ───────────────────────────────────────────────────────────────────────
echo "==> Tagging $TAG"
git tag -a "$TAG" -m "Release $TAG"

# ── Push ──────────────────────────────────────────────────────────────────────
echo "==> Pushing branch and tag"
git push --atomic origin "$(git rev-parse --abbrev-ref HEAD)" "$TAG"

echo ""
echo "Done. CI will build and push registry.cern.ch/mbi-vienna/aai-bridge:${TAG}"
