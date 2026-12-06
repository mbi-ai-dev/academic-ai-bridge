# Changelog

All notable changes to mbi-academic-ai-bridge are documented here.
## [0.4.1] — 2026-12-06

### CI/CD

- Add GitHub Actions workflow with ghcr.io image ([`ca6467b`](ca6467b0a7416d92dfadff0e0b26158f0d074633))

### Miscellaneous

- Point docs, quadlet and release script to GitHub ([`9efb2de`](9efb2de33fbc7d56bafca443fdae0f78c03da41b))
## [0.4.0] — 2026-10-21

### Bug Fixes

- Replace deprecated event loop calls with asyncio.get_running_loop in proxy_chat ([`f86f265`](f86f2651d7bd74cf1ed0d53b3242963bd937130c))
- Add type checks and logging for tool call parsing errors ([`8bb1e5a`](8bb1e5a6d52a674826375a909b282077d580e84d))
- Update container name in academic-ai-bridge.container and improve usage instructions in pretty_log.py ([`e67563c`](e67563c57b4da1a7d6a0c0f2bb5b92c5a1cba376))
- Normalize 'developer' role to 'system' and suppress <think> for tool-selection requests ([`97a1a52`](97a1a529d3b40548d7a70087b9c3d41305696401))
- Log upstream error response body for easier debugging ([`c06e6a0`](c06e6a0a4336d0c4a0ac79e59cc6c97d19a194ac))
- Fold system/developer messages into user role for upstream compatibility ([`850d6ef`](850d6ef222dfcf889d1a56207cd930a379c93d8e))
- Correct the name of the container to aai-bridge ([`71c146a`](71c146a0c11c0440e7a06625988429e6624150f6))
- Correct the name of the container to aai-bridge ([`d73c923`](d73c923d4ab59b6b0ea85bbbee26b7d60e7fe103))
- Auto-retry without temperature on reasoning-model conflict; surface real upstream error in streaming ([`70ae085`](70ae085eb63ef761e7e582a549a88e47b5930ea9))

### Documentation

- Add verified model and capability table ([`87ec149`](87ec1493bc2ff914a3694a0fc36f02fad27eb817))
- Track Fly.io deployment requirements ([`aeeb494`](aeeb494184be5a2b18e7c11da8b25d681ffa8934))

### Features

- Implement prompt-injected tool calling and message translation for upstream API ([`305d4cf`](305d4cf905b8399fc4d934c597dd759cb3f3162b))
- Add MIT license and SPDX identifiers to source files ([`ad85b61`](ad85b61a8dff73b164570b2667d835786de0ea48))
- Enhance proxy_chat to support native tool forwarding and improved message translation ([`73e55dc`](73e55dc72fc6dd0911777451cf75d381b4430143))
- Add pretty_log script for enhanced JSON log output formatting ([`f1ddc31`](f1ddc31a3187a1baac66d6bfb4b5a5b5a55ccfd1))
- Apply mods by R. Klugseder ([`a366cc6`](a366cc605ac0e313db336bb8ecf75abaff72c8eb))
- Move to port 8000 ([`08754bc`](08754bc84c47ef09a83f052ab6036ab10019fd1c))
- Profiles, provenance and upstream validation (VfGH-LLM-Studie) ([`da2a186`](da2a1863bb7cc1d8b7cff2d3c8144160169c233a))

### Miscellaneous

- Merge ([`0a9e493`](0a9e493e5bf78ad48d73e1b423547a371f52d98d))
- Fix test procedure ([`5ba4922`](5ba492214f5a45238dab4f93645ef0e3f3e361af))

### Performance

- Learn per-model temperature rejection to avoid a doomed request every turn ([`22c8d97`](22c8d973441db022bd3e16b19cca8a511c10e3ee))
## [0.3.0] — 2026-04-08

### Bug Fixes

- Adapt also tests and change the precommit hook ([`39f14f4`](39f14f403609a2018cf4e65000875930f873eb9a))
- Add check for HARBOR credentials being passed to the pipeline ([`a6e82e4`](a6e82e4c2da71753d09ddc830c90b3c5a245470d))
- Debugging the stream response ([`9407524`](94075248082600a6a754a9a1419f6ea3ca260dca))

### Features

- Add a models endpoint and fix up the response for OpenUI compatibility ([`cbd6072`](cbd6072e1e358702eabb760d8b5b869a372bf43f))
- Add tool calling and other features to support OpenCode ([`a1119fd`](a1119fd47c7ef20c59f363e6fd8ef1e18d2d69d4))
- Add tests for the new features ([`a53809a`](a53809a99b595b8e87086cedfb64f01d5ac8732d))
- Separate secrets in the quadlet ([`0052b41`](0052b4117cf3f62cd7a87c34741e686c4d07b263))
- Add debug mode for logging request/response payloads and update environment configuration ([`97024e4`](97024e439437d4dac0d1cb9aceba9c72063970bf))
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
