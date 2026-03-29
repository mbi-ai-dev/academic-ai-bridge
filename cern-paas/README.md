# OpenShift / OKD4 Deployment

This directory contains manifests for deploying the Academic AI Bridge on OKD4.

## Files

- [deployment.yaml](deployment.yaml) — `Deployment`, `ConfigMap`, `Service`, and `Route`

## Prerequisites

- `oc` CLI logged in to the target OKD4 cluster
- A project/namespace already created: `oc project <your-namespace>`
- Write access to the container registry (`registry.cern.ch/mbi-vienna/academic-ai-bridge`)

## Deploy

```bash
oc apply -f openshift/deployment.yaml
```

## Configuration

### Target URL

The upstream LLM API endpoint is set via the `academic-ai-bridge` ConfigMap, key `target_url`. Edit [deployment.yaml](deployment.yaml) before applying, or patch it afterwards:

```bash
oc patch configmap academic-ai-bridge \
  --type merge \
  -p '{"data":{"target_url":"https://your-upstream/api/v1/llm/chat"}}'
```

### Bearer token (access control)

To restrict who can use the bridge, create a Secret with an `api_key`:

```bash
oc create secret generic academic-ai-bridge \
  --from-literal=api_key=<your-secret-token>
```

The deployment mounts this as `ACADEMIC_BRIDGE_API_KEY`. Callers must then include:

```http
Authorization: Bearer <your-secret-token>
```

The secret is `optional: true` — if absent, the bearer token check is skipped. This is useful during initial setup but **the secret should always be set in production**.

To rotate the key:

```bash
oc create secret generic academic-ai-bridge \
  --from-literal=api_key=<new-token> \
  --dry-run=client -o yaml | oc apply -f -
oc rollout restart deployment/academic-ai-bridge
```

## Security context

The pod runs with OKD4's default SCC constraints:

- `runAsNonRoot: true` — OKD4 assigns the UID via SCC
- `readOnlyRootFilesystem: true`
- `allowPrivilegeEscalation: false`
- All Linux capabilities dropped

A `tmpfs` volume is mounted at `/tmp` for uvicorn's temporary files.

## TLS

The `Route` terminates TLS at the edge (OKD4 router) and redirects plain HTTP to HTTPS. No TLS configuration is needed inside the container.

## Useful commands

```bash
# Check rollout status
oc rollout status deployment/academic-ai-bridge

# Tail logs
oc logs -f deployment/academic-ai-bridge

# Restart after config change
oc rollout restart deployment/academic-ai-bridge

# Get the public URL
oc get route academic-ai-bridge -o jsonpath='{.spec.host}'
```
