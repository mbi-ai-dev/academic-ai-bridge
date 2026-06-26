# Architecture

The bridge translates [OpenAI-compatible](https://platform.openai.com/docs/api-reference/chat) chat-completion requests into the Academic AI LLM API format.

```text
OpenCode / any OpenAI-compatible client
        │
        │  POST /v1/chat/completions
        │  Authorization: Bearer <bridge-api-key>
        ▼
academic-ai-bridge   (this service, port 5001)
        │
        │  POST /api/v1/llm/chat
        │  X-Client-ID / X-Client-Secret  (fixed, from AAI_BRIDGE_CLIENT_ID / AAI_BRIDGE_CLIENT_SECRET)
        ▼
Academic AI LLM API
```

The bridge maps the university response schema back to the OpenAI schema so that any OpenAI-compatible client works transparently.

---

## Credentials

The bridge holds a single fixed pair of upstream credentials — `AAI_BRIDGE_CLIENT_ID` and `AAI_BRIDGE_CLIENT_SECRET` — set at deployment time as environment variables. All requests to the upstream API are made with these credentials; clients never supply or see them.

Client access is controlled by the optional gateway key (`AAI_BRIDGE_API_KEY`, see below).

- ✅ **Credentials never leave the server** — only the bridge process holds them
- ✅ **TLS-protected** — Cloudflare Tunnel / OpenShift Route ensures all traffic travels over HTTPS

---

## Optional gateway key

Setting the `AAI_BRIDGE_API_KEY` environment variable activates a simple access gate: every request must carry a matching bearer token:

```http
Authorization: Bearer <bridge-api-key>
```

This is useful when the bridge is exposed on a public URL and you want to restrict it to known clients (e.g. your team) without deploying a full auth service. When `AAI_BRIDGE_API_KEY` is unset, the check is skipped (useful for local development).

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

The upstream timeout defaults to **300 seconds** (5 minutes), which is sufficient for slow reasoning models (o3) and heavy code-generation tasks. It is configurable via the `AAI_BRIDGE_UPSTREAM_TIMEOUT` environment variable. During streaming, heartbeat chunks are emitted every 10 seconds so the client receives continuous feedback regardless of how long the upstream takes.

---

## Configuration reference

| Variable                      | Default                        | Description                                                         |
| ----------------------------- | ------------------------------ | ------------------------------------------------------------------- |
| `AAI_BRIDGE_BASE_URL`         | production URL                 | Base URL of the upstream API                                        |
| `AAI_BRIDGE_TARGET_URL`       | `<BASE_URL>/api/v1/llm/chat`   | Chat endpoint                                                       |
| `AAI_BRIDGE_MODELS_URL`       | `<BASE_URL>/api/v1/llm/models` | Models endpoint                                                     |
| `AAI_BRIDGE_CLIENT_ID`        | *(required)*                   | Fixed upstream client ID, set at deployment time                    |
| `AAI_BRIDGE_CLIENT_SECRET`    | *(required)*                   | Fixed upstream client secret, set at deployment time                |
| `AAI_BRIDGE_API_KEY`          | *(unset)*                      | Gateway key; when set all requests must supply it as a bearer token |
| `AAI_BRIDGE_UPSTREAM_TIMEOUT` | `300`                          | Upstream response timeout in seconds                                |
| `AAI_BRIDGE_DEBUG`            | *(unset)*                      | Set to `1` or `true` to log full request/response payloads         |
