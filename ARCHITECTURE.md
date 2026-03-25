# How It Works

The bridge translates [OpenAI-compatible](https://platform.openai.com/docs/api-reference/chat) chat-completion requests into the OEAW academic-ai LLM API format.

```text
OpenCode / any OpenAI-compatible client
        │
        │  POST /v1/chat/completions
        │  X-Client-ID: <user's own id>
        │  X-Client-Secret: <user's own secret>
        ▼
academic-ai-bridge   (this service, port 5001)
        │
        │  POST /api/v1/llm/chat
        │  X-Client-ID / X-Client-Secret  (forwarded unchanged)
        ▼
OEAW academic-ai LLM API  (authenticates each user independently)
```

The bridge maps the university response schema back to the OpenAI schema so that any OpenAI-compatible client works transparently.

## Authentication model

University credentials are passed **per-request** as HTTP headers. Each user uses their own pair — the bridge never stores or caches them.

- ✅ **Multi-user** — every caller authenticates with their own credentials
- ✅ **No server secrets** — the container/process holds nothing sensitive
- ✅ **Full audit trail** — the university API sees each user's own ID
- ✅ **TLS-protected** — Cloudflare Tunnel ensures credentials travel over HTTPS only
