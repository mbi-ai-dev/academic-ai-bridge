# SPDX-FileCopyrightText: 2026 Dietrich Liko <Dietrich.Liko@oeaw.ac.at>, Marietta Blau Institute, Austrian Academy of Sciences
# SPDX-License-Identifier: MIT

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any, List, cast

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "msg": record.getMessage(),
        }
        if isinstance(record.args, dict):
            entry.update(cast(dict[str, Any], record.args))
            record.args = None
        return json.dumps(entry)


_handler = logging.StreamHandler()
_handler.setFormatter(_JsonFormatter())
logging.basicConfig(level=logging.INFO, handlers=[_handler])
log = logging.getLogger("academic_ai_bridge")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_DEFAULT_BASE_URL = "https://ca-backend-oeawai-prod.mangoisland-0cb63bf1.swedencentral.azurecontainerapps.io"
_BASE_URL = os.getenv("AAI_BRIDGE_BASE_URL", _DEFAULT_BASE_URL)
TARGET_URL = os.getenv("AAI_BRIDGE_TARGET_URL", f"{_BASE_URL}/api/v1/llm/chat")
MODELS_URL = os.getenv("AAI_BRIDGE_MODELS_URL", f"{_BASE_URL}/api/v1/llm/models")

# Upstream credentials — fixed for the deployment, loaded from env vars
CLIENT_ID = os.getenv("AAI_BRIDGE_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("AAI_BRIDGE_CLIENT_SECRET", "")

# Bridge bearer-token gate — set AAI_BRIDGE_API_KEY to enable
API_KEY = os.getenv("AAI_BRIDGE_API_KEY", "")

# Debug mode — log full request/response payloads
_DEBUG = os.getenv("AAI_BRIDGE_DEBUG", "") not in ("", "0", "false")

# Upstream timeout — generous for slow reasoning models and code generation
_UPSTREAM_TIMEOUT = float(os.getenv("AAI_BRIDGE_UPSTREAM_TIMEOUT", "300"))
# How often to emit a "still thinking" heartbeat during streaming
_HEARTBEAT_INTERVAL = 10.0

# Status codes that warrant an upstream retry (rate-limit or transient server error)
_RETRY_STATUS_CODES = frozenset((401, 429, 502, 503, 504))

# Models observed to reject 'temperature' when reasoningEffort is left
# unspecified (learned at runtime — see _is_temperature_reasoning_conflict).
# Per-process only; resets on restart and isn't shared across replicas.
_TEMPERATURE_REJECTING_MODELS: set[str] = set()

# ---------------------------------------------------------------------------
# HTTP client — module-scope for connection pooling
# ---------------------------------------------------------------------------

_http_client = httpx.AsyncClient(
    limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
    timeout=httpx.Timeout(None, connect=10.0, read=_UPSTREAM_TIMEOUT),
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not CLIENT_ID or not CLIENT_SECRET:
        raise RuntimeError(
            "AAI_BRIDGE_CLIENT_ID and AAI_BRIDGE_CLIENT_SECRET must be set"
        )
    yield
    await _http_client.aclose()


app = FastAPI(title="Academic AI Bridge", lifespan=lifespan)

# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class FunctionDefinition(BaseModel):
    name: str
    description: str | None = None
    parameters: dict[str, Any] | None = None


class Tool(BaseModel):
    type: str = "function"
    function: FunctionDefinition


class FunctionCall(BaseModel):
    name: str
    arguments: str  # JSON-encoded string


class ToolCall(BaseModel):
    id: str
    type: str = "function"
    function: FunctionCall


class Message(BaseModel):
    role: str
    content: str | None = None
    tool_calls: List[ToolCall] | None = None
    tool_call_id: str | None = None
    name: str | None = None


class ChatCompletionRequest(BaseModel):
    model: str
    messages: List[Message]
    temperature: float | None = 0.7
    stream: bool | None = False
    tools: List[Tool] | None = None
    tool_choice: str | dict[str, Any] | None = None
    reasoning_effort: str | None = Field(default=None, alias="reasoningEffort")

    model_config = {"populate_by_name": True}


class ClientCredentials(BaseModel):
    client_id: str
    client_secret: str


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


def verify_token(authorization: str | None) -> None:
    """Raise HTTPException(401) if the bearer token is invalid.

    Current impl: static compare against AAI_BRIDGE_API_KEY.
    Replace this body when the real auth scheme lands (JWT/OIDC).
    """
    if not API_KEY:
        return
    raw_token = authorization.removeprefix("Bearer ").strip() if authorization else ""
    if raw_token != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")


def get_credentials(
    authorization: Annotated[str | None, Header(description="Bearer token")] = None,
) -> ClientCredentials:
    """Verify the bearer token and return the deployment's upstream credentials.

    Upstream Academic AI credentials are fixed for the deployment and loaded from
    AAI_BRIDGE_CLIENT_ID / AAI_BRIDGE_CLIENT_SECRET env vars.
    Bearer-token verification is delegated to verify_token(), the seam for the
    upcoming auth scheme (JWT/OIDC).
    """
    verify_token(authorization)
    if not CLIENT_ID or not CLIENT_SECRET:
        raise HTTPException(
            status_code=500,
            detail="Server misconfiguration: upstream credentials not set",
        )
    return ClientCredentials(client_id=CLIENT_ID, client_secret=CLIENT_SECRET)


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


async def _post_with_retry(
    url: str, headers: dict[str, str], payload: dict[str, Any]
) -> dict[str, Any]:
    """POST to upstream with retry on transient errors.

    Retries up to 3 attempts on rate-limit / server-error responses
    (401/429/502/503/504) and on idle keep-alive resets, with exponential
    backoff (2 s, 4 s).  Read-timeouts are never retried — they risk
    double-billing an already-started LLM call.
    """
    last_exc: Exception | None = None
    for attempt in range(3):
        if attempt > 0:
            await asyncio.sleep(2**attempt)
        try:
            resp = await _http_client.post(url, headers=headers, json=payload)
            if resp.status_code in _RETRY_STATUS_CODES and attempt < 2:
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
                continue
            resp.raise_for_status()
            return resp.json()
        except httpx.ReadTimeout:
            raise
        except (httpx.RemoteProtocolError, httpx.ConnectError) as exc:
            # Azure Container Apps silently closes idle keep-alive connections;
            # retry once since no LLM call was started.
            if attempt < 2:
                last_exc = exc
                continue
            raise
        except httpx.HTTPStatusError:
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("unreachable")  # pragma: no cover


def _is_temperature_reasoning_conflict(response: httpx.Response) -> bool:
    """Detect the upstream's "temperature requires reasoningEffort='none'" 400.

    Some models (observed for claude-opus-4-6, gpt-5.5) default to a
    reasoning/adaptive-thinking mode when ``reasoningEffort`` is omitted, and
    that mode rejects ``temperature``. Other models (gpt-4o, Mistral) always
    accept ``temperature`` and reject the ``reasoningEffort`` field outright.
    There's no way to tell which kind a model is up front — detect the
    conflict from the error message instead of hardcoding model names, so
    newly added reasoning models are handled automatically.
    """
    try:
        message = str(
            response.json().get("meta", {}).get("error", {}).get("message", "")
        )
    except ValueError:
        return False
    return "temperature" in message.lower() and "reasoningeffort" in message.lower()


async def _fetch_upstream(
    headers: dict[str, str], payload: dict[str, Any]
) -> dict[str, Any]:
    try:
        return await _post_with_retry(TARGET_URL, headers, payload)
    except httpx.HTTPStatusError as exc:
        if (
            exc.response.status_code == 400
            and "temperature" in payload
            and _is_temperature_reasoning_conflict(exc.response)
        ):
            model = payload.get("model")
            if isinstance(model, str):
                _TEMPERATURE_REJECTING_MODELS.add(model)
            log.warning(
                "temperature_reasoning_conflict",
                {
                    "event": "temperature_reasoning_conflict",
                    "model": model,
                },
            )
            fallback_payload = {k: v for k, v in payload.items() if k != "temperature"}
            return await _post_with_retry(TARGET_URL, headers, fallback_payload)
        raise


# ---------------------------------------------------------------------------
# SSE helpers
# ---------------------------------------------------------------------------


def _sse_delta(
    completion_id: str,
    model: str,
    delta: dict[str, Any],
    finish_reason: str | None = None,
) -> str:
    return "data: {}\n\n".format(
        json.dumps(
            {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "model": model,
                "choices": [
                    {"index": 0, "delta": delta, "finish_reason": finish_reason}
                ],
            }
        )
    )


def _sse_keepalive() -> str:
    """SSE comment — keeps the connection alive without emitting a data event."""
    return ": keepalive\n\n"


# ---------------------------------------------------------------------------
# Tool call parsing
# ---------------------------------------------------------------------------


def _parse_tool_calls(data: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Extract tool calls from an upstream response data dict (native format).

    Handles both camelCase (``toolCalls``) and snake_case (``tool_calls``).
    """
    raw = data.get("toolCalls") or data.get("tool_calls")
    if not raw:
        return None
    if not isinstance(raw, list):
        log.warning(
            "tool_call_parse",
            {
                "event": "tool_call_parse",
                "error": "toolCalls is not a list",
                "value": str(raw)[:200],
            },
        )
        return None
    result: list[dict[str, Any]] = []
    for tc in cast(list[Any], raw):
        if not isinstance(tc, dict):
            continue
        tc_d = cast(dict[str, Any], tc)
        fn: Any = tc_d.get("function", {})
        if not isinstance(fn, dict):
            fn = {}
        fn_d = cast(dict[str, Any], fn)
        arguments: Any = fn_d.get("arguments", "{}")
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments)
        result.append(
            {
                "id": tc_d.get("id", f"call_{uuid.uuid4().hex[:8]}"),
                "type": "function",
                "function": {
                    "name": fn_d.get("name", ""),
                    "arguments": arguments,
                },
            }
        )
    return result or None


def _parse_tool_calls_from_content(
    content: str,
) -> tuple[list[dict[str, Any]] | None, str]:
    """Parse prompt-injected tool calls from LLM output.

    4-stage extraction:
    1. Strip markdown fences (any language tag, not just ``json``)
    2. Direct ``json.loads``
    3. Balanced-brace scan — handles trailing prose after the JSON block
    4. Mistral literal-newline fix — retries with literal \\n replaced by \\\\n

    Also tolerates unknown ``type`` fields inside tool-call entries (e.g.
    Mistral emits ``"type":"bash"`` instead of ``"type":"function"``).

    Returns ``(tool_calls, cleaned_content)``.  ``cleaned_content`` has the
    JSON block stripped; ``content`` is returned unchanged when no valid
    tool-call block is found.
    """
    # Stage 1: find fenced block (any language tag)
    fence_match = re.search(r"```\w*\s*(\{.*?\})\s*```", content, re.DOTALL)
    if fence_match:
        candidate = fence_match.group(1)
        prefix = content[: fence_match.start()].rstrip()
        suffix = content[fence_match.end() :].lstrip()
        cleaned = (prefix + (" " if prefix and suffix else "") + suffix).strip()
    else:
        candidate = content.strip()
        cleaned = ""

    def _calls_from_data(data: dict[str, Any]) -> list[dict[str, Any]] | None:
        raw = data.get("tool_calls")
        if not raw or not isinstance(raw, list):
            return None
        result: list[dict[str, Any]] = []
        for tc in cast(list[Any], raw):
            if not isinstance(tc, dict):
                continue
            tc_d = cast(dict[str, Any], tc)
            name: Any = tc_d.get("name", "")
            arguments: Any = tc_d.get("arguments", {})
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments)
            result.append(
                {
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                }
            )
        return result or None

    # Stage 2: direct parse
    try:
        data = json.loads(candidate)
        if isinstance(data, dict):
            calls = _calls_from_data(cast(dict[str, Any], data))
            if calls:
                return calls, cleaned
    except json.JSONDecodeError:
        pass

    # Stages 3 & 4: balanced-brace extraction + Mistral literal-newline fix
    start = candidate.find("{")
    if start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(candidate)):
            c = candidate[i]
            if esc:
                esc = False
                continue
            if c == "\\":
                esc = True
                continue
            if c == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    extracted = candidate[start : i + 1]
                    for text in (extracted, extracted.replace("\n", "\\n")):
                        try:
                            data = json.loads(text)
                            if isinstance(data, dict):
                                calls = _calls_from_data(cast(dict[str, Any], data))
                                if calls:
                                    return calls, cleaned
                        except json.JSONDecodeError:
                            pass
                    break

    return None, content


# ---------------------------------------------------------------------------
# Message translation
# ---------------------------------------------------------------------------


def _merge_consecutive_roles(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge adjacent messages with the same role, joining content with \\n\\n.

    The upstream API requires strictly alternating user/assistant roles.
    """
    merged: list[dict[str, Any]] = []
    for msg in messages:
        if merged and merged[-1]["role"] == msg["role"]:
            merged[-1]["content"] = (
                (merged[-1].get("content") or "") + "\n\n" + (msg.get("content") or "")
            )
        else:
            merged.append(dict(msg))
    return merged


def _reconstruct_assistant_raw(tool_calls: list[ToolCall]) -> dict[str, Any]:
    """Reverse-translate an OpenAI assistant message with ``tool_calls`` back to
    the raw fenced-JSON format the model originally produced."""
    calls: list[dict[str, Any]] = []
    for tc in tool_calls:
        try:
            arguments: Any = json.loads(tc.function.arguments)
        except json.JSONDecodeError:
            arguments = tc.function.arguments
        calls.append({"name": tc.function.name, "arguments": arguments})
    block = "```json\n{}\n```".format(json.dumps({"tool_calls": calls}, indent=2))
    return {"role": "assistant", "content": block}


def _fold_tool_results(
    tool_messages: list[Message],
    id_to_name: dict[str, str],
) -> dict[str, Any]:
    """Merge consecutive ``tool`` role messages into a single ``user`` message."""
    lines: list[str] = []
    for msg in tool_messages:
        name = id_to_name.get(msg.tool_call_id or "", msg.tool_call_id or "unknown")
        lines.append(f"Tool result for `{name}`:\n{msg.content or ''}")
    return {"role": "user", "content": "\n\n".join(lines)}


_TOOL_SYSTEM_PROMPT = """\
You have access to the following tools. Use them when needed to answer the user's request.

{tool_schemas}

When you want to call a tool, respond with ONLY this JSON block and nothing else:
```json
{{"tool_calls": [{{"name": "<tool_name>", "arguments": {{...}}}}]}}
```
When you have enough information to answer directly, respond in plain text without any JSON block."""


def _render_tool_instructions(tools: list[Tool]) -> str:
    schemas: list[str] = []
    for tool in tools:
        fn = tool.function
        entry: dict[str, Any] = {"name": fn.name}
        if fn.description:
            entry["description"] = fn.description
        if fn.parameters:
            entry["parameters"] = fn.parameters
        schemas.append(json.dumps(entry, indent=2))
    return _TOOL_SYSTEM_PROMPT.format(tool_schemas="\n\n".join(schemas))


def _translate_messages_for_upstream(
    messages: list[Message],
    tools: list[Tool],
) -> list[dict[str, Any]]:
    """Translate an OpenAI-format message list to plain upstream messages.

    - Tool instructions + system/developer content are accumulated and flushed
      into the next ``user`` message (or prepended as a new user message if none
      exists) — the upstream only accepts 'user' and 'assistant' roles.
    - ``assistant`` messages with ``tool_calls`` are reconstructed as the raw
      fenced-JSON block the model would have produced.
    - ``tool`` role messages are folded into a ``user`` message immediately
      following the preceding assistant tool-call message.
    - ``tools`` and ``tool_choice`` are NOT forwarded — the upstream API rejects them.
    - Consecutive same-role messages are merged to satisfy the upstream's
      strict alternating-role requirement.
    """
    tool_instructions = _render_tool_instructions(tools)
    out: list[dict[str, Any]] = []
    # Tool instructions lead; system/developer content is appended here and
    # flushed into the next user message.
    pending: list[str] = [tool_instructions]
    i = 0

    while i < len(messages):
        msg = messages[i]

        if msg.role in ("system", "developer"):
            pending.append(msg.content or "")

        elif msg.role == "user":
            content = msg.content or ""
            if pending:
                content = "\n\n".join(pending) + "\n\n" + content
                pending = []
            out.append({"role": "user", "content": content})

        elif msg.role == "assistant" and msg.tool_calls:
            out.append(_reconstruct_assistant_raw(msg.tool_calls))
            # Lookahead: consume all consecutive tool messages that follow
            id_to_name = {tc.id: tc.function.name for tc in msg.tool_calls}
            tool_msgs: list[Message] = []
            j = i + 1
            while j < len(messages) and messages[j].role == "tool":
                tool_msgs.append(messages[j])
                j += 1
            if tool_msgs:
                out.append(_fold_tool_results(tool_msgs, id_to_name))
                i = j - 1  # skip the consumed tool messages

        elif msg.role == "assistant":
            out.append({"role": "assistant", "content": msg.content or ""})

        # Orphan tool messages (no preceding assistant tool_calls) are dropped.
        i += 1

    if pending:
        # No user message found to inject into — prepend as a user message.
        out.insert(0, {"role": "user", "content": "\n\n".join(pending)})

    return _merge_consecutive_roles(out)


def _normalize_roles(messages: list[Message]) -> list[dict[str, Any]]:
    """Convert messages to only 'user'/'assistant' roles accepted by the upstream.

    'system' and 'developer' messages are folded into the content of the next
    'user' message.  If no user message follows, they become a 'user' message.
    'tool' results are converted to 'user' messages.
    Consecutive same-role messages are merged to satisfy the upstream's strict
    alternating-role requirement.
    """
    out: list[dict[str, Any]] = []
    pending: list[str] = []
    for msg in messages:
        if msg.role in ("system", "developer"):
            pending.append(msg.content or "")
        elif msg.role == "user":
            content = msg.content or ""
            if pending:
                content = "\n\n".join(pending) + "\n\n" + content
                pending = []
            out.append({"role": "user", "content": content})
        elif msg.role == "tool":
            # Fold tool results into user messages — upstream has no native tool role
            name = msg.name or msg.tool_call_id or "tool"
            content = f"Tool result for `{name}`:\n{msg.content or ''}"
            if pending:
                content = "\n\n".join(pending) + "\n\n" + content
                pending = []
            out.append({"role": "user", "content": content})
        else:
            if pending:
                out.append({"role": "user", "content": "\n\n".join(pending)})
                pending = []
            out.append({"role": msg.role, "content": msg.content or ""})
    if pending:
        out.append({"role": "user", "content": "\n\n".join(pending)})
    return _merge_consecutive_roles(out)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/v1/models")
async def list_models(
    creds: Annotated[ClientCredentials, Depends(get_credentials)],
) -> dict[str, Any]:
    """Fetch available models from the upstream API and return in OpenAI-compatible format."""
    headers = {
        "X-Client-ID": creds.client_id,
        "X-Client-Secret": creds.client_secret,
    }
    try:
        resp = await _http_client.get(MODELS_URL, headers=headers, timeout=30.0)
        resp.raise_for_status()
        upstream = resp.json()
    except httpx.HTTPStatusError as e:
        raise HTTPException(
            status_code=e.response.status_code,
            detail=f"University API error: {e.response.text}",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    models: List[dict[str, Any]] = [
        {
            "id": m.get("modelName", ""),
            "object": "model",
            "created": 1699000000,
            "owned_by": "bridge",
        }
        for m in upstream.get("data", [])
    ]
    return {"object": "list", "data": models}


@app.post("/v1/chat/completions", response_model=None)
async def proxy_chat(
    request: ChatCompletionRequest,
    creds: Annotated[ClientCredentials, Depends(get_credentials)],
) -> StreamingResponse | dict[str, Any]:
    """Translate an OpenAI-compatible chat request to the Academic AI LLM API."""
    headers = {
        "X-Client-ID": creds.client_id,
        "X-Client-Secret": creds.client_secret,
        "Content-Type": "application/json",
    }

    payload: dict[str, Any] = {
        "model": request.model,
    }
    # reasoningEffort is only meaningful for GPT/Claude reasoning models.
    # Google Gemini models reject "none" (and the field entirely for some
    # variants), so never forward it for gemini* models.
    supports_reasoning_effort = not request.model.startswith("gemini")
    if supports_reasoning_effort and request.reasoning_effort is not None:
        payload["reasoningEffort"] = request.reasoning_effort
    # temperature is only accepted by the upstream when reasoningEffort is
    # "none" (or not applicable, e.g. non-reasoning models). When
    # reasoningEffort is left unspecified, some reasoning models default to a
    # mode that rejects temperature — _fetch_upstream learns which ones via
    # _TEMPERATURE_REJECTING_MODELS, so we skip sending it for those up front
    # instead of paying for a doomed request on every single turn.
    if (
        not supports_reasoning_effort
        or request.reasoning_effort == "none"
        or (
            request.reasoning_effort is None
            and request.model not in _TEMPERATURE_REJECTING_MODELS
        )
    ):
        payload["temperature"] = request.temperature
    # maxCompletionTokens only for GPT models — Mistral rejects this parameter
    if request.model.startswith("gpt"):
        max_tokens_env = os.getenv("AAI_BRIDGE_MAX_COMPLETION_TOKENS")
        if max_tokens_env:
            payload["maxCompletionTokens"] = int(max_tokens_env)

    if request.tools:
        # Prompt-inject tool calling: tool instructions are baked into the
        # system prompt by _translate_messages_for_upstream. Do NOT forward
        # tools/tool_choice — the upstream API rejects them.
        payload["messages"] = _translate_messages_for_upstream(
            request.messages, request.tools
        )
    else:
        payload["messages"] = _normalize_roles(request.messages)

    if _DEBUG:
        log.info("debug_request", {"event": "debug_request", "payload": payload})

    if request.stream:
        completion_id = f"chatcmpl-{uuid.uuid4().hex}"

        # When tools are present, or when this is an OpenWebUI tool-selection
        # routing call (system/developer prompt starts with "Available Tools:"),
        # skip the <think> wrapper — it would corrupt JSON-only responses.
        def _is_tool_selection() -> bool:
            for msg in request.messages:
                if msg.role in ("system", "developer") and (
                    msg.content or ""
                ).startswith("Available Tools:"):
                    return True
            return False

        use_think = not request.tools and not _is_tool_selection()

        async def sse():
            loop = asyncio.get_running_loop()
            t0 = loop.time()

            upstream_task = asyncio.create_task(_fetch_upstream(headers, payload))

            if use_think:
                yield _sse_delta(
                    completion_id,
                    request.model,
                    {"role": "assistant", "content": "<think>\n"},
                )

            uni_data: dict[str, Any] | None = None
            upstream_error: Exception | None = None
            while True:
                elapsed = loop.time() - t0
                remaining = _UPSTREAM_TIMEOUT - elapsed
                if remaining <= 0:
                    upstream_task.cancel()
                    upstream_error = TimeoutError(
                        f"Upstream did not respond within {_UPSTREAM_TIMEOUT:.0f}s"
                    )
                    break
                try:
                    uni_data = await asyncio.wait_for(
                        asyncio.shield(upstream_task),
                        timeout=min(_HEARTBEAT_INTERVAL, remaining),
                    )
                    break
                except asyncio.TimeoutError:
                    if use_think:
                        elapsed_s = round(loop.time() - t0)
                        yield _sse_delta(
                            completion_id,
                            request.model,
                            {"content": f"thinking for {elapsed_s} seconds...\n"},
                        )
                    else:
                        yield _sse_keepalive()
                except Exception as exc:
                    upstream_error = exc
                    break

            duration_ms = round((loop.time() - t0) * 1000)

            if upstream_error is not None or uni_data is None:
                if isinstance(upstream_error, httpx.HTTPStatusError):
                    error_detail = upstream_error.response.text[:500]
                    log_error = error_detail
                else:
                    error_detail = str(upstream_error)
                    log_error = error_detail
                log.error(
                    "chat_request",
                    {
                        "event": "chat_request",
                        "client_id": creds.client_id,
                        "model": request.model,
                        "message_count": len(request.messages),
                        "duration_ms": duration_ms,
                        "status": "error",
                        "error": log_error,
                        "stream": True,
                    },
                )
                error_content = (
                    f"</think>\n\nError: {error_detail}"
                    if use_think
                    else f"Error: {error_detail}"
                )
                yield _sse_delta(
                    completion_id,
                    request.model,
                    {"role": "assistant", "content": error_content},
                    finish_reason="stop",
                )
                yield "data: [DONE]\n\n"
                return

            raw_data = uni_data["data"]
            raw_usage = raw_data.get("usage", {})
            raw_content = raw_data.get("content", "")

            if request.tools:
                tool_calls, content = _parse_tool_calls_from_content(raw_content)
                if tool_calls is None:
                    tool_calls = _parse_tool_calls(raw_data)
                    content = raw_content
            else:
                tool_calls = _parse_tool_calls(raw_data)
                content = raw_content

            if _DEBUG:
                log.info(
                    "debug_response",
                    {"event": "debug_response", "response": uni_data},
                )

            if tool_calls:
                finish_reason = "tool_calls"
                content = None
            else:
                finish_reason = raw_data.get("finishReason", "stop")

            log.info(
                "chat_request",
                {
                    "event": "chat_request",
                    "client_id": creds.client_id,
                    "model": request.model,
                    "message_count": len(request.messages),
                    "finish_reason": finish_reason,
                    "usage": raw_usage,
                    "duration_ms": duration_ms,
                    "status": "ok",
                    "stream": True,
                },
            )

            if tool_calls:
                yield _sse_delta(
                    completion_id,
                    request.model,
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "index": i,
                                "id": tc["id"],
                                "type": "function",
                                "function": tc["function"],
                            }
                            for i, tc in enumerate(tool_calls)
                        ],
                    },
                )
            else:
                yield _sse_delta(
                    completion_id,
                    request.model,
                    {"content": f"</think>\n\n{content}" if use_think else content},
                )

            yield _sse_delta(
                completion_id, request.model, {}, finish_reason=finish_reason
            )
            yield "data: [DONE]\n\n"

        return StreamingResponse(sse(), media_type="text/event-stream")

    # Non-streaming path
    t0 = time.monotonic()
    try:
        uni_data = await _fetch_upstream(headers, payload)
        duration_ms = round((time.monotonic() - t0) * 1000)
    except httpx.HTTPStatusError as e:
        duration_ms = round((time.monotonic() - t0) * 1000)
        log.warning(
            "chat_request",
            {
                "event": "chat_request",
                "client_id": creds.client_id,
                "model": request.model,
                "message_count": len(request.messages),
                "duration_ms": duration_ms,
                "status": "upstream_error",
                "upstream_status_code": e.response.status_code,
                "upstream_error_body": e.response.text[:500],
            },
        )
        raise HTTPException(
            status_code=e.response.status_code,
            detail=f"University API error: {e.response.text}",
        )
    except Exception as e:
        duration_ms = round((time.monotonic() - t0) * 1000)
        log.error(
            "chat_request",
            {
                "event": "chat_request",
                "client_id": creds.client_id,
                "model": request.model,
                "message_count": len(request.messages),
                "duration_ms": duration_ms,
                "status": "error",
                "error": str(e),
            },
        )
        raise HTTPException(status_code=500, detail=str(e))

    raw_data = uni_data["data"]
    raw_usage = raw_data.get("usage", {})
    raw_content = raw_data.get("content", "")

    if _DEBUG:
        log.info("debug_response", {"event": "debug_response", "response": uni_data})

    usage = {
        "prompt_tokens": raw_usage.get("promptTokens", 0),
        "completion_tokens": raw_usage.get("completionTokens", 0),
        "total_tokens": raw_usage.get("totalTokens", 0),
    }

    if request.tools:
        tool_calls, content = _parse_tool_calls_from_content(raw_content)
        if tool_calls is None:
            tool_calls = _parse_tool_calls(raw_data)
            content = raw_content
    else:
        tool_calls = _parse_tool_calls(raw_data)
        content = raw_content

    if tool_calls:
        finish_reason = "tool_calls"
        message: dict[str, Any] = {
            "role": "assistant",
            "content": None,
            "tool_calls": tool_calls,
        }
    else:
        finish_reason = raw_data.get("finishReason", "stop")
        message = {"role": "assistant", "content": content}

    log.info(
        "chat_request",
        {
            "event": "chat_request",
            "client_id": creds.client_id,
            "model": request.model,
            "message_count": len(request.messages),
            "finish_reason": finish_reason,
            "usage": raw_usage,
            "duration_ms": duration_ms,
            "status": "ok",
            "stream": False,
        },
    )

    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": request.model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": usage,
    }


def run() -> None:
    import uvicorn

    uvicorn.run(
        "academic_ai_bridge.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
    )


if __name__ == "__main__":
    run()
