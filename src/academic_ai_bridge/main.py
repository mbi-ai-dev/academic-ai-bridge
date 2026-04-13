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
import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from typing import Annotated, List, cast, Any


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

app = FastAPI(title="Academic AI Bridge")

# Upstream endpoints — override via env vars
_DEFAULT_BASE_URL = "https://ca-backend-oeawai-prod.mangoisland-0cb63bf1.swedencentral.azurecontainerapps.io"
_BASE_URL = os.getenv("ACADEMIC_BRIDGE_BASE_URL", _DEFAULT_BASE_URL)
TARGET_URL = os.getenv("ACADEMIC_BRIDGE_TARGET_URL", f"{_BASE_URL}/api/v1/llm/chat")
MODELS_URL = os.getenv("ACADEMIC_BRIDGE_MODELS_URL", f"{_BASE_URL}/api/v1/llm/models")

# Optional bearer token gate — set ACADEMIC_BRIDGE_API_KEY to enable
API_KEY = os.getenv("ACADEMIC_BRIDGE_API_KEY", "")

# Debug mode — log full request/response payloads (set ACADEMIC_BRIDGE_DEBUG=1)
_DEBUG = os.getenv("ACADEMIC_BRIDGE_DEBUG", "") not in ("", "0", "false")

# Upstream timeout — generous for slow reasoning models and code generation
_UPSTREAM_TIMEOUT = float(os.getenv("ACADEMIC_BRIDGE_UPSTREAM_TIMEOUT", "300"))
# How often to emit a "still thinking" heartbeat during streaming
_HEARTBEAT_INTERVAL = 10.0  # seconds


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


class ClientCredentials(BaseModel):
    client_id: str
    client_secret: str


# ---------------------------------------------------------------------------
# Helper functions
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


def _parse_tool_calls(data: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Extract tool calls from an upstream response data dict.

    Handles both camelCase (``toolCalls``) and snake_case (``tool_calls``) keys
    since the upstream convention is unknown for this field.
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
    for tc in raw:
        if not isinstance(tc, dict):
            log.warning(
                "tool_call_parse",
                {
                    "event": "tool_call_parse",
                    "error": "tool call entry is not a dict",
                    "value": str(tc)[:200],
                },
            )
            continue
        fn = tc.get("function", {})
        if not isinstance(fn, dict):
            fn = {}
        arguments = fn.get("arguments", "{}")
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments)
        result.append(
            {
                "id": tc.get("id", f"call_{uuid.uuid4().hex[:8]}"),
                "type": "function",
                "function": {
                    "name": fn.get("name", ""),
                    "arguments": arguments,
                },
            }
        )
    return result or None


async def _fetch_upstream(
    headers: dict[str, str], payload: dict[str, Any]
) -> dict[str, Any]:
    async with httpx.AsyncClient() as client:
        response = await client.post(
            TARGET_URL, headers=headers, json=payload, timeout=_UPSTREAM_TIMEOUT
        )
        response.raise_for_status()
        return response.json()


# ---------------------------------------------------------------------------
# Prompt-injected tool calling
# ---------------------------------------------------------------------------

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


def _parse_tool_calls_from_content(
    content: str,
) -> tuple[list[dict[str, Any]] | None, str]:
    """Parse prompt-injected tool calls from a fenced ```json block.

    Returns ``(tool_calls, cleaned_content)``.  ``cleaned_content`` has the
    JSON block stripped so only the conversational text remains.  If no valid
    tool-call block is found, returns ``(None, content)`` unchanged.
    """
    match = re.search(r"```json\s*(\{.*?\})\s*```", content, re.DOTALL)
    if not match:
        return None, content
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None, content

    raw_calls = data.get("tool_calls")
    if not raw_calls or not isinstance(raw_calls, list):
        return None, content

    result: list[dict[str, Any]] = []
    for tc in raw_calls:
        if not isinstance(tc, dict):
            log.warning(
                "tool_call_parse",
                {
                    "event": "tool_call_parse",
                    "error": "tool_calls entry is not a dict",
                    "value": str(tc)[:200],
                },
            )
            continue
        name = tc.get("name", "")
        arguments = tc.get("arguments", {})
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments)
        result.append(
            {
                "id": f"call_{uuid.uuid4().hex[:8]}",
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
        )

    cleaned = (
        content[: match.start()].rstrip() + content[match.end() :].lstrip()
    ).strip()
    return result or None, cleaned


def _reconstruct_assistant_raw(tool_calls: list[ToolCall]) -> dict[str, Any]:
    """Reverse-translate an OpenAI assistant message with ``tool_calls`` back to
    the raw fenced-JSON format the model originally produced.

    Used when re-forwarding multi-turn histories to the upstream API so the
    model sees a coherent conversation without native tool-call fields it does
    not understand.
    """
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


def _translate_messages_for_upstream(
    messages: list[Message],
    tools: list[Tool],
) -> list[dict[str, Any]]:
    """Translate an OpenAI-format message list to plain upstream messages.

    - Tool instructions are injected into the first ``system`` message, or a
      new one is prepended when none exists.
    - ``assistant`` messages with ``tool_calls`` are reconstructed as the raw
      fenced-JSON block the model would have produced.
    - ``tool`` role messages are folded into a ``user`` message immediately
      following the preceding assistant tool-call message.
    - ``tools`` and ``tool_choice`` are NOT forwarded — they are baked into
      the system prompt instead.
    """
    tool_instructions = _render_tool_instructions(tools)
    out: list[dict[str, Any]] = []
    injected = False
    i = 0

    while i < len(messages):
        msg = messages[i]

        if msg.role in ("system", "developer"):
            content = msg.content or ""
            if not injected:
                content = tool_instructions + "\n\n" + content
                injected = True
            out.append({"role": "system", "content": content})

        elif msg.role == "user":
            out.append({"role": "user", "content": msg.content or ""})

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

    if not injected:
        out.insert(0, {"role": "system", "content": tool_instructions})

    return out


def _normalize_roles(messages: list[Message]) -> list[dict[str, Any]]:
    """Convert messages to only 'user'/'assistant' roles accepted by the upstream.

    'system' and 'developer' messages are folded into the content of the next
    'user' message.  If no user message follows, they become a 'user' message.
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
        else:
            if pending:
                out.append({"role": "user", "content": "\n\n".join(pending)})
                pending = []
            out.append({"role": msg.role, "content": msg.content or ""})
    if pending:
        out.append({"role": "user", "content": "\n\n".join(pending)})
    return out


def get_credentials(
    authorization: Annotated[str | None, Header(description="Bearer token")] = None,
    x_client_id: Annotated[
        str | None, Header(description="Academic AI Client ID")
    ] = None,
    x_client_secret: Annotated[
        str | None, Header(description="Academic AI Client Secret")
    ] = None,
) -> ClientCredentials:
    """Extract upstream credentials from headers or an extended bearer token.

    Two formats are accepted:

    1. Separate headers (preferred when the client supports custom headers)::

           X-Client-ID: <id>
           X-Client-Secret: <secret>
           Authorization: Bearer <api_key>   # only required when API_KEY is set

    2. Extended bearer token (for clients that can only set ``Authorization``)::

           Authorization: Bearer <api_key>;ID:<client_id>;SECRET:<client_secret>

       Omit the API key entirely when the bridge has no gateway key::

           Authorization: Bearer ID:<client_id>;SECRET:<client_secret>
    """
    raw_token = authorization.removeprefix("Bearer ").strip() if authorization else ""

    # Parse extended token segments.
    # Two formats are supported:
    #   "<api_key>;ID:<id>;SECRET:<secret>"  (with gateway API key)
    #   "ID:<id>;SECRET:<secret>"            (no gateway API key)
    token_api_key = raw_token
    token_client_id: str | None = None
    token_client_secret: str | None = None
    if ";" in raw_token:
        parts = [p.strip() for p in raw_token.split(";")]
        first = parts[0].upper()
        if first.startswith("ID:") or first.startswith("SECRET:"):
            # No API key prefix — all parts are credential segments
            token_api_key = ""
            credential_parts = parts
        else:
            token_api_key = parts[0]
            credential_parts = parts[1:]
        for part in credential_parts:
            if part.upper().startswith("ID:"):
                token_client_id = part[3:]
            elif part.upper().startswith("SECRET:"):
                token_client_secret = part[7:]

    if API_KEY and token_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")

    client_id = x_client_id or token_client_id
    client_secret = x_client_secret or token_client_secret

    if not client_id or not client_secret:
        raise HTTPException(
            status_code=401,
            detail=(
                "Missing credentials: supply X-Client-ID/X-Client-Secret headers, "
                "or embed them in the bearer token as "
                "'Bearer <api_key>;ID:<client_id>;SECRET:<client_secret>'"
            ),
        )

    return ClientCredentials(client_id=client_id, client_secret=client_secret)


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
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(MODELS_URL, headers=headers, timeout=30.0)
            response.raise_for_status()
            upstream = response.json()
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
    """Translate an OpenAI-compatible chat request to the Academic AI LLM API.

    The caller supplies their own university credentials via ``X-Client-ID`` /
    ``X-Client-Secret`` headers, or encodes them in the bearer token as
    ``Bearer <api_key>;ID:<client_id>;SECRET:<client_secret>``.
    """
    headers = {
        "X-Client-ID": creds.client_id,
        "X-Client-Secret": creds.client_secret,
        "Content-Type": "application/json",
    }

    payload: dict[str, Any] = {
        "model": request.model,
        "temperature": request.temperature,
    }
    if request.tools:
        # Prompt-inject tool calling: translate messages and also forward
        # tools/tool_choice natively so the upstream can use whichever path it supports.
        payload["messages"] = _translate_messages_for_upstream(
            request.messages, request.tools
        )
        payload["tools"] = [t.model_dump() for t in request.tools]
        if request.tool_choice is not None:
            payload["tool_choice"] = request.tool_choice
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
                log.error(
                    "chat_request",
                    {
                        "event": "chat_request",
                        "client_id": creds.client_id,
                        "model": request.model,
                        "message_count": len(request.messages),
                        "duration_ms": duration_ms,
                        "status": "error",
                        "error": str(upstream_error),
                        "stream": True,
                    },
                )
                error_content = (
                    f"</think>\n\nError: {upstream_error}"
                    if use_think
                    else f"Error: {upstream_error}"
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
                    "debug_response", {"event": "debug_response", "response": uni_data}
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
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                TARGET_URL, headers=headers, json=payload, timeout=_UPSTREAM_TIMEOUT
            )
            response.raise_for_status()
            uni_data = response.json()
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
        "object": "chat.completion",
        "model": request.model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": usage,
    }


def run() -> None:
    import uvicorn

    uvicorn.run(
        "academic_ai_bridge.main:app",
        host="0.0.0.0",
        port=5001,
        reload=False,
    )


if __name__ == "__main__":
    run()
