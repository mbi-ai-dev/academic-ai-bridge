# Bridge to Academic AI


A lightweight proxy that lets any [OpenAI-compatible](https://platform.openai.com/docs/api-reference/chat) tool — such as [OpenCode](https://opencode.ai) or [OpenWebUI](https://openwebui.com/) — use the Austrian Academic AI service without modification.

**Service URL:** `https://acad-ai-bridge-blau.1251000.xyz`

**Authors:**

- [Dietrich Liko](mailto:Dietrich.Liko@oeaw.ac.at) — Marietta Blau Institute, Austrian Academy of Sciences
- Claude (Anthropic) — AI pair-programming assistant


---

## Table of Contents

- [Bridge to Academic AI](#bridge-to-academic-ai)
  - [Table of Contents](#table-of-contents)
  - [Authentication](#authentication)
    - [1. Bridge access token (bearer token)](#1-bridge-access-token-bearer-token)
    - [2. Academic AI credentials (custom headers)](#2-academic-ai-credentials-custom-headers)
  - [API](#api)
    - [`POST /v1/chat/completions`](#post-v1chatcompletions)
      - [Request](#request)
      - [Response](#response)
  - [Connecting a client](#connecting-a-client)
    - [OpenCode](#opencode)
    - [OpenWebUI](#openwebui)
    - [curl](#curl)

---

## Authentication

Requests require two layers of credentials:

### 1. Bridge access token (bearer token)

When the bridge is deployed with `ACADEMIC_BRIDGE_API_KEY` set, every request must include a bearer token:

```http
Authorization: Bearer <bridge-api-key>
```

This token is issued by the bridge operator (e.g. the CERN deployment admin) and controls who may use the service. Without it, the request is rejected with `401` before reaching the upstream API.

If `ACADEMIC_BRIDGE_API_KEY` is not set, this check is skipped (useful for local development).

### 2. Academic AI credentials (custom headers)

Every request must also carry your personal Academic AI credentials:

```http
X-Client-ID:     <your-academic-ai-client-id>
X-Client-Secret: <your-academic-ai-client-secret>
```

The bridge forwards these unchanged to the upstream API and never stores them.

---

## API

Interactive API docs (Swagger UI) are available at:
**`https://acad-ai-bridge-blau.1251000.xyz/docs`**

### `POST /v1/chat/completions`

Drop-in replacement for the [OpenAI Chat Completions endpoint](https://platform.openai.com/docs/api-reference/chat/create).

#### Request

```http
POST /v1/chat/completions
Host: acad-ai-bridge-blau.1251000.xyz
Authorization:   Bearer <bridge-api-key>
X-Client-ID:     <your-mbi-client-id>
X-Client-Secret: <your-mbi-client-secret>
Content-Type:    application/json

{
  "model": "gpt-4o",
  "messages": [
    { "role": "user", "content": "Hello!" }
  ],
  "temperature": 0.7
}
```

#### Response

```json
{
  "choices": [
    {
      "message": { "role": "assistant", "content": "Hello! How can I help?" },
      "finish_reason": "stop"
    }
  ],
  "usage": { "prompt_tokens": 9, "completion_tokens": 12, "total_tokens": 21 }
}
```

---

## Connecting a client

### OpenCode

Add the following to your `~/.config/opencode/config.json`:

```json
{
  "providers": {
    "openai": {
      "api_base": "https://acad-ai-bridge-blau.1251000.xyz/v1",
      "api_key": "<bridge-api-key>",
      "default_headers": {
        "X-Client-ID": "<your-mbi-client-id>",
        "X-Client-Secret": "<your-mbi-client-secret>"
      }
    }
  }
}
```

### OpenWebUI

1. Go to **Settings → Connections → OpenAI API**.
2. Set the base URL to `https://acad-ai-bridge-blau.1251000.xyz/v1`.
3. Set the **API Key** field to `<bridge-api-key>` (sent as `Authorization: Bearer ...`).
4. In the **Request Headers** field paste:

```json
{
  "X-Client-ID": "<your-mbi-client-id>",
  "X-Client-Secret": "<your-mbi-client-secret>"
}
```

### curl

```bash
curl https://acad-ai-bridge-blau.1251000.xyz/v1/chat/completions \
  -H "Authorization: Bearer <bridge-api-key>" \
  -H "X-Client-ID: <your-mbi-client-id>" \
  -H "X-Client-Secret: <your-mbi-client-secret>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

---

> For how the bridge works internally see [ARCHITECTURE.md](ARCHITECTURE.md).
> For local development, deployment, and releasing see [DEVELOPMENT.md](DEVELOPMENT.md).
> For deploying on CERN's PaaS (OKD4) see [cern-paas/README.md](cern-paas/README.md).
