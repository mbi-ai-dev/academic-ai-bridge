# Architecture

The bridge translates [OpenAI-compatible](https://platform.openai.com/docs/api-reference/chat) chat-completion requests into the Academic AI LLM API format.

```text
OpenCode / any OpenAI-compatible client
        │
        │  POST /v1/chat/completions
        │  Authorization: Bearer <token>
        │  X-Client-ID: <user's own id>        ← optional, see Credentials
        │  X-Client-Secret: <user's own secret> ← optional, see Credentials
        ▼
academic-ai-bridge   (this service, port 5001)
        │
        │  POST /api/v1/llm/chat
        │  X-Client-ID / X-Client-Secret  (forwarded unchanged)
        ▼
Academic AI LLM API  (authenticates each user independently)
```

The bridge maps the university response schema back to the OpenAI schema so that any OpenAI-compatible client works transparently.

---

## Credentials

University credentials are passed **per-request**. Each user uses their own pair — the bridge never stores or caches them.

Two delivery formats are supported:

**1. Separate headers** (preferred when the client supports custom headers)

```http
X-Client-ID: <id>
X-Client-Secret: <secret>
Authorization: Bearer <api_key>   # only required when ACADEMIC_BRIDGE_API_KEY is set
```

**2. Extended bearer token** (for clients that can only set `Authorization`)

```http
Authorization: Bearer <api_key>;ID:<client_id>;SECRET:<client_secret>
```

The `<api_key>` segment may be empty when the bridge has no gateway key:

```http
Authorization: Bearer ;ID:<client_id>;SECRET:<client_secret>
```

The bridge parses the semicolon-delimited segments and extracts the credentials before forwarding the request upstream.

- ✅ **Multi-user** — every caller authenticates with their own credentials
- ✅ **No server secrets** — the container/process holds nothing sensitive
- ✅ **Full audit trail** — the university API sees each user's own ID
- ✅ **TLS-protected** — Cloudflare Tunnel / OpenShift Route ensures credentials travel over HTTPS only

---

## Optional gateway key

Setting the `ACADEMIC_BRIDGE_API_KEY` environment variable activates a simple access gate: every request must carry a matching bearer token. This is useful when the bridge is exposed on a public URL and you want to restrict it to known clients (e.g. your team) without deploying a full auth service.

When the extended bearer format is used, the first semicolon-delimited segment is validated as the gateway key.

---

## Endpoints

### `GET /health`

Liveness probe. Returns `{"status": "ok"}`. Used by the container health check and Kubernetes probes.

### `GET /v1/models`

Fetches the model list from the upstream API and converts it to the OpenAI `/v1/models` format. Clients use this to populate their model selector.

### `POST /v1/chat/completions`

Main inference endpoint. Accepts the full OpenAI chat completions request body and returns an OpenAI-compatible response. Supports non-streaming and streaming (`"stream": true`) modes, and tool calling.

---

## Streaming

The upstream API is non-streaming: it returns the full response in one HTTP reply. The bridge simulates an OpenAI-compatible Server-Sent Events (SSE) stream so that clients get progressive feedback:

1. **Immediate response** — the `StreamingResponse` is returned to the client before the upstream call completes, so the connection is established instantly.
2. **Opening `<think>` block** — a `<think>\n` delta is emitted right away. Clients that understand reasoning tags (e.g. Open WebUI) render this as a collapsible thinking section; others display it as text.
3. **Heartbeat chunks** — while waiting for the upstream, a `thinking for N seconds...\n` delta is emitted every 10 seconds. This keeps the SSE connection alive through proxies and load balancers, and gives the user visible progress.
4. **Content delivery** — once the upstream responds, the think block is closed (`</think>\n\n`) and the actual content is emitted, followed by a final empty delta carrying `finish_reason`.

```text
client ◀── data: {"delta": {"role":"assistant","content":"<think>\n"}}
client ◀── data: {"delta": {"content":"thinking for 10 seconds...\n"}}
client ◀── data: {"delta": {"content":"thinking for 20 seconds...\n"}}
client ◀── data: {"delta": {"content":"</think>\n\nHere is the answer..."}}
client ◀── data: {"delta": {}, "finish_reason": "stop"}
client ◀── data: [DONE]
```

---

## Tool calling

The bridge supports the OpenAI [tool calling](https://platform.openai.com/docs/guides/function-calling) protocol. Tools are forwarded to the upstream in the request payload; the bridge parses `toolCalls` (camelCase) or `tool_calls` (snake_case) from the upstream response and converts them to the OpenAI format.

### The multi-turn flow

Tool calling is a cooperative protocol — the LLM never executes tools itself. It only decides *whether* to call a tool and *with what arguments*. The client runs the tool and reports back.

```text
1. Client sends messages + tool definitions
        │
        ▼
2. LLM returns finish_reason: "tool_calls"
   with tool_calls: [{id, function: {name, arguments}}]
        │
        ▼
3. Client executes the tool locally
        │
        ▼
4. Client re-sends conversation + tool result as role:"tool" message
        │
        ▼
5. LLM produces final answer, finish_reason: "stop"
```

This loop repeats until the LLM responds with text (`finish_reason: "stop"`) rather than another tool call.

### When does the LLM call a tool?

- The user's request requires data the LLM doesn't have (current time, live prices, database lookups, etc.)
- A tool's `description` matches the user's intent
- `tool_choice: "auto"` (default) lets the LLM decide; `"none"` forces a text reply; passing a specific function name forces that tool

### Streaming with tool calls

When `tools` are present in the request, the `<think>` heartbeat is replaced by SSE comment keep-alive lines (`: keepalive`). These are invisible to the client but prevent idle-connection timeouts. Tool call deltas are emitted as a single chunk once the upstream responds:

```text
client ◀── : keepalive
client ◀── : keepalive
client ◀── data: {"delta": {"role":"assistant","content":null,
                  "tool_calls": [{"index":0,"id":"call_abc",
                  "function":{"name":"get_weather","arguments":"{\"location\":\"Vienna\"}"}}]}}
client ◀── data: {"delta": {}, "finish_reason": "tool_calls"}
client ◀── data: [DONE]
```

---

## Timeout

The upstream timeout defaults to **300 seconds** (5 minutes), which is sufficient for slow reasoning models (o3) and heavy code-generation tasks. It is configurable via the `ACADEMIC_BRIDGE_UPSTREAM_TIMEOUT` environment variable. During streaming, heartbeat chunks are emitted every 10 seconds so the client receives continuous feedback regardless of how long the upstream takes.

---

## Configuration reference

| Variable                          | Default                          | Description                                                            |
| --------------------------------- | -------------------------------- | ---------------------------------------------------------------------- |
| `ACADEMIC_BRIDGE_BASE_URL`        | production URL                   | Base URL of the upstream API                                           |
| `ACADEMIC_BRIDGE_TARGET_URL`      | `<BASE_URL>/api/v1/llm/chat`     | Chat endpoint                                                          |
| `ACADEMIC_BRIDGE_MODELS_URL`      | `<BASE_URL>/api/v1/llm/models`   | Models endpoint                                                        |
| `ACADEMIC_BRIDGE_API_KEY`         | *(unset)*                        | Gateway key; when set all requests must supply it as a bearer token    |
| `ACADEMIC_BRIDGE_UPSTREAM_TIMEOUT`| `300`                            | Upstream response timeout in seconds                                   |
