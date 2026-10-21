# SPDX-FileCopyrightText: 2026 Dietrich Liko <Dietrich.Liko@oeaw.ac.at>, Marietta Blau Institute, Austrian Academy of Sciences
# SPDX-License-Identifier: MIT

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import tomllib
from typing import Annotated, Any, List, cast

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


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

_PROFILE_DIR = Path(__file__).parent / "profiles"
_TOOL_PROMPT_PATH = Path(__file__).parent / "tool_prompt.v1.txt"
TOOL_PROMPT_VERSION = "v1"


@dataclass(frozen=True)
class UpstreamProfile:
    name: str
    base_url: str
    chat_path: str
    models_path: str
    response_schema: str
    default_capabilities: dict[str, Any]
    model_capabilities: dict[str, dict[str, Any]]

    def capabilities_for(self, model: str) -> dict[str, Any]:
        capabilities = dict(self.default_capabilities)
        for pattern, overrides in self.model_capabilities.items():
            if fnmatch.fnmatchcase(model.lower(), pattern.lower()):
                capabilities.update(overrides)
        return capabilities


def _load_profile(name: str) -> UpstreamProfile:
    path = _PROFILE_DIR / f"{name}.toml"
    if not path.is_file():
        raise RuntimeError(f"Unknown AAI_BRIDGE_PROFILE {name!r}: {path} not found")
    with path.open("rb") as profile_file:
        data = tomllib.load(profile_file)
    base_url = os.getenv("AAI_BRIDGE_BASE_URL", data["base_url"]).rstrip("/")
    if not base_url:
        raise RuntimeError(
            f"Profile {name!r} needs AAI_BRIDGE_BASE_URL to be configured"
        )
    chat_path = data["chat_path"]
    models_path = data["models_path"]
    if not chat_path and not os.getenv("AAI_BRIDGE_TARGET_URL"):
        raise RuntimeError(
            f"Profile {name!r} needs AAI_BRIDGE_TARGET_URL to be configured"
        )
    if not models_path and not os.getenv("AAI_BRIDGE_MODELS_URL"):
        raise RuntimeError(
            f"Profile {name!r} needs AAI_BRIDGE_MODELS_URL to be configured"
        )
    response_schema = data["response_schema"]
    if response_schema not in {"oeaw", "univie"}:
        raise RuntimeError(
            f"Profile {name!r} selects unsupported response schema {response_schema!r}"
        )
    capabilities = data["capabilities"]
    return UpstreamProfile(
        name=name,
        base_url=base_url,
        chat_path=chat_path,
        models_path=models_path,
        response_schema=response_schema,
        default_capabilities=capabilities["default"],
        model_capabilities=capabilities.get("models", {}),
    )


PROFILE = _load_profile(os.getenv("AAI_BRIDGE_PROFILE", "oeaw"))
TARGET_URL = os.getenv(
    "AAI_BRIDGE_TARGET_URL", f"{PROFILE.base_url}{PROFILE.chat_path}"
)
MODELS_URL = os.getenv(
    "AAI_BRIDGE_MODELS_URL", f"{PROFILE.base_url}{PROFILE.models_path}"
)
try:
    BRIDGE_VERSION = version("academic-ai-bridge")
except PackageNotFoundError:
    BRIDGE_VERSION = "0.0.0+unknown"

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


@app.middleware("http")
async def add_bridge_headers(request: Request, call_next):
    response = await call_next(request)
    _bridge_headers(
        response,
        tool_prompt_used=bool(getattr(request.state, "tool_prompt_used", False)),
    )
    return response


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
    temperature: float | None = None
    stream: bool | None = False
    tools: List[Tool] | None = None
    tool_choice: str | dict[str, Any] | None = None
    reasoning_effort: str | None = Field(default=None, alias="reasoningEffort")
    max_completion_tokens: int | None = Field(
        default=None, alias="max_completion_tokens"
    )

    model_config = {"populate_by_name": True}


class ClientCredentials(BaseModel):
    client_id: str
    client_secret: str


class UpstreamData(BaseModel):
    model_config = ConfigDict(extra="allow")

    content: str | None = None
    id: str | None = None
    model: str | None = None
    finishReason: str | None = None
    usage: dict[str, Any]
    toolCalls: list[dict[str, Any]] | None = None
    tool_calls: list[dict[str, Any]] | None = None

    @model_validator(mode="after")
    def has_content_or_tool_calls(self) -> UpstreamData:
        if self.content is None and self.toolCalls is None and self.tool_calls is None:
            raise ValueError("data must include content or toolCalls")
        return self


class UpstreamResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    data: UpstreamData
    id: str | None = None
    model: str | None = None


class UpstreamModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    modelName: str


class UpstreamModelsResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    data: list[UpstreamModel]


class OEAWUpstreamResponse(UpstreamResponse):
    data: UpstreamData


class UnivieUpstreamResponse(UpstreamResponse):
    data: UpstreamData


class OEAWUpstreamModelsResponse(UpstreamModelsResponse):
    data: list[UpstreamModel]


class UnivieUpstreamModelsResponse(UpstreamModelsResponse):
    data: list[UpstreamModel]


_PROFILE_RESPONSE_MODELS: dict[str, type[UpstreamResponse]] = {
    "oeaw": OEAWUpstreamResponse,
    "univie": UnivieUpstreamResponse,
}
_PROFILE_MODELS_RESPONSE_MODELS: dict[str, type[UpstreamModelsResponse]] = {
    "oeaw": OEAWUpstreamModelsResponse,
    "univie": UnivieUpstreamModelsResponse,
}


@dataclass(frozen=True)
class UpstreamCall:
    request: dict[str, Any]
    response: Any
    status: int


class UpstreamSchemaMismatch(Exception):
    def __init__(self, detail: list[dict[str, Any]], raw: Any) -> None:
        self.detail = detail
        self.raw = raw


@app.exception_handler(UpstreamSchemaMismatch)
async def upstream_schema_mismatch_handler(
    request: Request, exc: UpstreamSchemaMismatch
) -> JSONResponse:
    del request
    return JSONResponse(
        status_code=502,
        content={
            "error": "upstream_schema_mismatch",
            "detail": exc.detail,
            "raw": exc.raw,
        },
    )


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
) -> tuple[dict[str, Any], int]:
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
            try:
                body = resp.json()
            except ValueError as exc:
                raise UpstreamSchemaMismatch(
                    detail=[
                        {
                            "type": "json_invalid",
                            "loc": [],
                            "msg": "Upstream returned invalid JSON",
                        }
                    ],
                    raw={"body": resp.text},
                ) from exc
            return body, resp.status_code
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
    headers: dict[str, str],
    payload: dict[str, Any],
    allow_param_fallback: bool = False,
) -> UpstreamCall:
    try:
        response, status = await _post_with_retry(TARGET_URL, headers, payload)
        return UpstreamCall(request=payload, response=response, status=status)
    except httpx.HTTPStatusError as exc:
        if (
            allow_param_fallback
            and exc.response.status_code == 400
            and "temperature" in payload
            and _is_temperature_reasoning_conflict(exc.response)
        ):
            log.warning(
                "temperature_reasoning_conflict",
                {
                    "event": "temperature_reasoning_conflict",
                    "model": payload.get("model"),
                },
            )
            fallback_payload = {k: v for k, v in payload.items() if k != "temperature"}
            response, status = await _post_with_retry(
                TARGET_URL, headers, fallback_payload
            )
            return UpstreamCall(
                request=fallback_payload, response=response, status=status
            )
        raise


async def _fetch_model_names(creds: ClientCredentials) -> list[str]:
    headers = {
        "X-Client-ID": creds.client_id,
        "X-Client-Secret": creds.client_secret,
    }
    response = await _http_client.get(MODELS_URL, headers=headers, timeout=30.0)
    response.raise_for_status()
    try:
        raw = response.json()
        models_response_model = _PROFILE_MODELS_RESPONSE_MODELS[PROFILE.response_schema]
        validated = models_response_model.model_validate(raw)
    except (ValueError, ValidationError) as exc:
        raw_value: Any
        try:
            raw_value = response.json()
        except ValueError:
            raw_value = response.text
        errors: list[dict[str, Any]]
        if isinstance(exc, ValidationError):
            errors = [
                {
                    "type": error["type"],
                    "loc": list(error["loc"]),
                    "msg": error["msg"],
                }
                for error in exc.errors(include_url=False)
            ]
        else:
            errors = [{"msg": str(exc)}]
        raise UpstreamSchemaMismatch(
            detail=errors,
            raw=raw_value,
        ) from exc
    return [model.modelName for model in validated.data]


def _validated_upstream_data(
    response: Any,
) -> tuple[Any, dict[str, Any]]:
    try:
        response_model = _PROFILE_RESPONSE_MODELS[PROFILE.response_schema]
        validated = response_model.model_validate(response)
    except ValidationError as exc:
        details = [
            {
                "type": error["type"],
                "loc": list(error["loc"]),
                "msg": error["msg"],
            }
            for error in exc.errors(include_url=False)
        ]
        raise UpstreamSchemaMismatch(
            detail=details,
            raw=response,
        ) from exc
    data = cast(dict[str, Any], validated.data.model_dump(exclude_unset=True))
    return response, data


def _bridge_headers(response: Response, tool_prompt_used: bool = False) -> None:
    response.headers["X-Bridge-Version"] = BRIDGE_VERSION
    response.headers["X-Bridge-Profile"] = PROFILE.name
    if tool_prompt_used:
        response.headers["X-Bridge-Tool-Prompt-Version"] = TOOL_PROMPT_VERSION


# ---------------------------------------------------------------------------
# SSE helpers
# ---------------------------------------------------------------------------


_FINISH_REASON_MAP = {"max_tokens": "length", "safety": "content_filter"}


def _normalize_finish_reason(value: str | None) -> str:
    """Map upstream finish reasons (e.g. Gemini's "STOP") to OpenAI's lowercase set."""
    if not value:
        return "stop"
    lowered = value.lower()
    return _FINISH_REASON_MAP.get(lowered, lowered)


def _sse_delta(
    completion_id: str,
    model: str,
    delta: dict[str, Any],
    finish_reason: str | None = None,
    extra_fields: dict[str, Any] | None = None,
) -> str:
    event: dict[str, Any] = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if extra_fields:
        event.update(extra_fields)
    return "data: {}\n\n".format(json.dumps(event))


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
            continue
        fn_d = cast(dict[str, Any], fn)
        name = fn_d.get("name")
        if not isinstance(name, str) or not name or "arguments" not in fn_d:
            continue
        arguments: Any = fn_d["arguments"]
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments)
        result.append(
            {
                "id": tc_d.get("id", f"call_{uuid.uuid4().hex[:8]}"),
                "type": "function",
                "function": {
                    "name": name,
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
                return None
            tc_d = cast(dict[str, Any], tc)
            name: Any = tc_d.get("name")
            if not isinstance(name, str) or not name or "arguments" not in tc_d:
                return None
            arguments: Any = tc_d["arguments"]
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


_TOOL_SYSTEM_PROMPT = _TOOL_PROMPT_PATH.read_text(encoding="utf-8")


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


@app.get("/v1/models", response_model=None)
async def list_models(
    creds: Annotated[ClientCredentials, Depends(get_credentials)],
) -> dict[str, Any] | Response:
    """Fetch available models from the upstream API and return in OpenAI-compatible format."""
    try:
        model_names = await _fetch_model_names(creds)
    except httpx.HTTPStatusError as exc:
        return Response(
            content=exc.response.content,
            status_code=exc.response.status_code,
            headers={
                "content-type": exc.response.headers.get(
                    "content-type", "application/json"
                )
            },
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=502, detail=f"University API request failed: {exc}"
        ) from exc

    models: List[dict[str, Any]] = [
        {
            "id": model_name,
            "object": "model",
            "created": 1699000000,
            "owned_by": "bridge",
        }
        for model_name in model_names
    ]
    return {"object": "list", "data": models}


@app.get("/v1/bridge/info", response_model=None)
async def bridge_info(
    creds: Annotated[ClientCredentials, Depends(get_credentials)],
) -> dict[str, Any] | Response:
    try:
        model_names = await _fetch_model_names(creds)
    except httpx.HTTPStatusError as exc:
        return Response(
            content=exc.response.content,
            status_code=exc.response.status_code,
            headers={
                "content-type": exc.response.headers.get(
                    "content-type", "application/json"
                )
            },
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=502, detail=f"University API request failed: {exc}"
        ) from exc

    return {
        "version": BRIDGE_VERSION,
        "profile": PROFILE.name,
        "upstream_base_url": PROFILE.base_url,
        "tool_prompt_version": TOOL_PROMPT_VERSION,
        "models": [
            {"id": model_name, "capabilities": PROFILE.capabilities_for(model_name)}
            for model_name in model_names
        ],
    }


def _tool_parse_error(
    raw_data: dict[str, Any], raw_content: str, tool_calls: list[dict[str, Any]] | None
) -> dict[str, str] | None:
    if "toolCalls" in raw_data or "tool_calls" in raw_data:
        raw_calls = raw_data.get("toolCalls", raw_data.get("tool_calls"))
        if not isinstance(raw_calls, list) or any(
            not isinstance(call, dict)
            or not isinstance(call.get("function"), dict)
            or not isinstance(call["function"].get("name"), str)
            or not call["function"]["name"]
            or "arguments" not in call["function"]
            for call in raw_calls
        ):
            return {"message": "Upstream returned a malformed native tool-call payload"}
    if tool_calls is None and "tool_calls" in raw_content:
        return {"message": "Unable to parse prompt-injected tool calls from content"}
    return None


def _upstream_metadata(
    call: UpstreamCall,
    duration_ms: int,
    tool_parse_error: dict[str, str] | None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "profile": PROFILE.name,
        "url": TARGET_URL,
        "request": call.request,
        "response": call.response,
        "status": call.status,
        "duration_ms": duration_ms,
    }
    if tool_parse_error is not None:
        metadata["tool_parse_error"] = tool_parse_error
    return metadata


def _openai_usage(raw_usage: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw_usage is None:
        return None

    def convert(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                re.sub(r"(?<!^)(?=[A-Z])", "_", key).lower(): convert(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [convert(item) for item in value]
        return value

    return cast(dict[str, Any], convert(raw_usage))


@app.post("/v1/chat/completions", response_model=None)
async def proxy_chat(
    request: ChatCompletionRequest,
    creds: Annotated[ClientCredentials, Depends(get_credentials)],
    http_request: Request,
    raw_mode: Annotated[str | None, Header(alias="X-Bridge-Raw")] = None,
    allow_param_fallback: Annotated[
        str | None, Header(alias="X-Bridge-Allow-Param-Fallback")
    ] = None,
) -> StreamingResponse | Response | dict[str, Any]:
    """Translate an OpenAI-compatible chat request to the Academic AI LLM API."""
    capabilities = PROFILE.capabilities_for(request.model)
    if request.reasoning_effort is not None:
        if not capabilities["supports_reasoning_effort"]:
            raise HTTPException(
                status_code=400,
                detail=f"Profile {PROFILE.name!r} does not support reasoning_effort for {request.model!r}",
            )
        if request.reasoning_effort not in capabilities["reasoning_effort_values"]:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported reasoning_effort for profile {PROFILE.name!r}: {request.reasoning_effort!r}",
            )
    if request.temperature is not None and not capabilities["supports_temperature"]:
        raise HTTPException(
            status_code=400,
            detail=f"Profile {PROFILE.name!r} does not support temperature for {request.model!r}",
        )
    if (
        request.max_completion_tokens is not None
        and not capabilities["supports_max_completion_tokens"]
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Profile {PROFILE.name!r} does not support max_completion_tokens for {request.model!r}",
        )
    http_request.state.tool_prompt_used = bool(request.tools)

    headers = {
        "X-Client-ID": creds.client_id,
        "X-Client-Secret": creds.client_secret,
        "Content-Type": "application/json",
    }

    payload: dict[str, Any] = {
        "model": request.model,
    }
    if request.reasoning_effort is not None:
        payload["reasoningEffort"] = request.reasoning_effort
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    max_tokens = request.max_completion_tokens
    if max_tokens is None and capabilities["supports_max_completion_tokens"]:
        configured_max_tokens = os.getenv("AAI_BRIDGE_MAX_COMPLETION_TOKENS")
        if configured_max_tokens:
            try:
                max_tokens = int(configured_max_tokens)
            except ValueError as exc:
                raise HTTPException(
                    status_code=500,
                    detail="AAI_BRIDGE_MAX_COMPLETION_TOKENS must be an integer",
                ) from exc
    if max_tokens is not None:
        if not capabilities["supports_max_completion_tokens"]:
            raise HTTPException(
                status_code=400,
                detail=f"Profile {PROFILE.name!r} does not support max_completion_tokens for {request.model!r}",
            )
        payload["maxCompletionTokens"] = max_tokens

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

            upstream_task = asyncio.create_task(
                _fetch_upstream(headers, payload, allow_param_fallback == "1")
            )

            if use_think:
                yield _sse_delta(
                    completion_id,
                    request.model,
                    {"role": "assistant", "content": "<think>\n"},
                )

            upstream_call: UpstreamCall | None = None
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
                    upstream_call = await asyncio.wait_for(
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

            if upstream_error is not None or upstream_call is None:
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

            try:
                raw_response, raw_data = _validated_upstream_data(
                    upstream_call.response
                )
            except UpstreamSchemaMismatch as exc:
                yield _sse_delta(
                    completion_id,
                    request.model,
                    {
                        "role": "assistant",
                        "content": f"Upstream schema mismatch: {exc.detail}",
                    },
                    finish_reason="stop",
                    extra_fields=(
                        {
                            "x_upstream": _upstream_metadata(
                                upstream_call, duration_ms, None
                            )
                        }
                        if raw_mode == "1"
                        else None
                    ),
                )
                yield "data: [DONE]\n\n"
                return
            raw_usage = raw_data.get("usage")
            raw_content = raw_data.get("content") or ""
            response_model = (
                raw_response.get("model") or raw_data.get("model") or request.model
            )

            if request.tools:
                tool_calls, content = _parse_tool_calls_from_content(raw_content)
                if tool_calls is None:
                    tool_calls = _parse_tool_calls(raw_data)
                    content = raw_content
            else:
                tool_calls = _parse_tool_calls(raw_data)
                content = raw_content
            parse_error = _tool_parse_error(raw_data, raw_content, tool_calls)

            if _DEBUG:
                log.info(
                    "debug_response",
                    {"event": "debug_response", "response": raw_response},
                )

            if tool_calls:
                finish_reason = "tool_calls"
                content = None
            else:
                finish_reason = _normalize_finish_reason(raw_data.get("finishReason"))

            log.info(
                "chat_request",
                {
                    "event": "chat_request",
                    "client_id": creds.client_id,
                    "model": response_model,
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
                    response_model,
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
                    response_model,
                    {"content": f"</think>\n\n{content}" if use_think else content},
                )

            final_fields: dict[str, Any] = {}
            stream_usage = _openai_usage(raw_usage)
            if stream_usage is not None:
                final_fields["usage"] = stream_usage
            if raw_mode == "1":
                final_fields["x_upstream"] = _upstream_metadata(
                    upstream_call, duration_ms, parse_error
                )
            yield _sse_delta(
                completion_id,
                response_model,
                {},
                finish_reason=finish_reason,
                extra_fields=final_fields,
            )
            yield "data: [DONE]\n\n"

        stream_response = StreamingResponse(sse(), media_type="text/event-stream")
        _bridge_headers(stream_response, tool_prompt_used=bool(request.tools))
        return stream_response

    # Non-streaming path
    t0 = time.monotonic()
    try:
        upstream_call = await _fetch_upstream(
            headers, payload, allow_param_fallback == "1"
        )
        duration_ms = round((time.monotonic() - t0) * 1000)
    except httpx.HTTPStatusError as exc:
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
                "upstream_status_code": exc.response.status_code,
                "upstream_error_body": exc.response.text[:500],
            },
        )
        return Response(
            content=exc.response.content,
            status_code=exc.response.status_code,
            headers={
                "content-type": exc.response.headers.get(
                    "content-type", "application/json"
                )
            },
        )
    except httpx.RequestError as exc:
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
                "error": str(exc),
            },
        )
        raise HTTPException(
            status_code=502, detail=f"University API request failed: {exc}"
        ) from exc

    raw_response, raw_data = _validated_upstream_data(upstream_call.response)
    raw_usage = raw_data.get("usage")
    raw_content = raw_data.get("content") or ""

    if _DEBUG:
        log.info(
            "debug_response", {"event": "debug_response", "response": raw_response}
        )

    usage = _openai_usage(raw_usage)

    if request.tools:
        tool_calls, content = _parse_tool_calls_from_content(raw_content)
        if tool_calls is None:
            tool_calls = _parse_tool_calls(raw_data)
            content = raw_content
    else:
        tool_calls = _parse_tool_calls(raw_data)
        content = raw_content
    parse_error = _tool_parse_error(raw_data, raw_content, tool_calls)

    if tool_calls:
        finish_reason = "tool_calls"
        message: dict[str, Any] = {
            "role": "assistant",
            "content": None,
            "tool_calls": tool_calls,
        }
    else:
        finish_reason = _normalize_finish_reason(raw_data.get("finishReason"))
        message = {"role": "assistant", "content": content}

    completion_model = (
        raw_response.get("model") or raw_data.get("model") or request.model
    )
    completion_id = (
        raw_response.get("id") or raw_data.get("id") or f"chatcmpl-{uuid.uuid4().hex}"
    )
    response_body: dict[str, Any] = {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": completion_model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }
    if usage is not None:
        response_body["usage"] = usage
    if raw_mode == "1":
        response_body["x_upstream"] = _upstream_metadata(
            upstream_call, duration_ms, parse_error
        )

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

    return response_body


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
