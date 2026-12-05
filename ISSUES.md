# Issues

## Deploy the container on Fly.io

The existing deployment configuration is a Podman Quadlet unit for a host running
systemd. Fly.io runs the image on a Machine, so the Quadlet settings do not
configure Fly automatically. Add and verify a Fly deployment configuration that
covers the following:

- Configure Fly to run the image on port `8000`; confirm the application is
  reachable on the Machine's network interface and decide whether Fly's public
  HTTPS proxy replaces the current Cloudflare Tunnel.
- Provide `AAI_BRIDGE_CLIENT_ID`, `AAI_BRIDGE_CLIENT_SECRET`, and the optional
  `AAI_BRIDGE_API_KEY` using Fly secrets rather than the Quadlet
  `EnvironmentFile`.
- Configure a health check against `/health` and verify Machine restart behavior.
- Choose and validate Fly memory and CPU sizing under real workload. The
  Quadlet's `Memory=256m`, read-only filesystem, tmpfs, dropped capabilities,
  and user settings are not automatically carried over.
- Verify Fly's request and proxy timeouts against upstream calls that may take
  up to 300 seconds, including long periods without streamed response data.
- Verify Fly can pull the image from `ghcr.io` (public package), and document how Fly
  deployments are updated when a new image is published.
- Decide whether to add Fly deployment to CI or keep deployment as an explicit
  manual step; no Fly deployment is currently configured in the pipeline.

### Container build and release behavior

The GitHub Actions workflow builds and publishes the container image on every push to
`main` (tagged `main`) and on every version tag. A version tag publishes the
versioned image and aliases including `latest`, then the workflow creates the
GitHub release. Therefore, building the container is part of CI, but it is not
exclusive to a formal release. The release script creates and pushes the
version tag that triggers the release pipeline.
