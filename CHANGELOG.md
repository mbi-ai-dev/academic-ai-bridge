# Changelog

All notable changes to mbi-academic-ai-bridge are documented here.
## [0.2.0] — 2026-03-29

### Bug Fixes

- Update Containerfile to correct working directory and environment variables ([`65424eb`](65424eb4485b42f107c82b8b60619100999b8c9a))
- Update Containerfile to build wheel and install from dist ([`f3dc6ff`](f3dc6ffc100109fd6704ff002499c36f631b8f4d))
- Add Bearer token to curl ([`a56b8ca`](a56b8cad6e8ddfbd7f8a7b7aeedf2c4483f95f29))

### Features

- Add sources configuration for hatchling build tool ([`823ba9d`](823ba9d8cc1c0f686ac673ca34c83a4547fc5e3a))
- Add scripts for testing chat completions with remote and local servers. Fix the containerfile ([`c8a4d64`](c8a4d64fb4a0c2f41e567bcb0759400c89499e9e))
- Enhance authentication with bearer token support and logging in the proxy service ([`9b6dfc1`](9b6dfc16465daf369d000e636c1c27f596cb3c13))
## [0.1.0] — 2026-03-27

### Features

- Move to python 3.12 ([`2930fe4`](2930fe41c490355c9cf9de85d967b5ab3911cfdb))

### Miscellaneous

- Refactor Dockerfile to use multi-stage build for improved dependency management ([`c73c0ff`](c73c0fff7acd06353fb2449e6216fbccaae89891))
- Update Docker build context for python image in CI configuration ([`9ef4b2b`](9ef4b2bfa1c40f15c4bc20f9dbcc0b1c553c8035))
## [0.0.2] — 2026-03-26

### Miscellaneous

- Only one pipeline for pushing a tag ([`09f4dcd`](09f4dcd2c6f0f6f20fd4ba5c3338f3ae347ffd8f))
## [0.0.1] — 2026-03-26

### Miscellaneous

- Initial commit ([`91c3cdb`](91c3cdb366963a67c15364d92894e7ffe7872c26))
- Add ruff and mypy for CI pipline ([`1e26b77`](1e26b771d4af8e8e2e8c81fe93082be27c8bfd75))
- Add pytest-cov ([`4bd21e4`](4bd21e4d7062634cd5a59af46a12c5e89c428aef))
