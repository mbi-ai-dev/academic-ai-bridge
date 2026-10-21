# SPDX-FileCopyrightText: 2026 Dietrich Liko <Dietrich.Liko@oeaw.ac.at>, Marietta Blau Institute, Austrian Academy of Sciences
# SPDX-License-Identifier: MIT

"""
Tests for academic_ai_bridge.main

Strategy
--------
- Use FastAPI's built-in TestClient (synchronous, runs the ASGI app in-process).
- Mock outbound httpx calls with respx so the real university API is never contacted.
- Cover:
    1.  Happy path – full schema translation from university response → OpenAI response.
    2.  Optional fields – finishReason and usage absent in university response.
    3.  Upstream credentials – env-loaded CLIENT_ID and CLIENT_SECRET are forwarded
        to the upstream as X-CLIENT-ID / X-CLIENT-SECRET custom headers.
    4.  Upstream 4xx – HTTPStatusError is mapped to the same HTTP status code.
    5.  Upstream 5xx – same mapping.
    6.  Network error – unexpected exception becomes HTTP 500.
    7.  Request validation – missing required fields returns HTTP 422.
    8.  Auth – client-facing bearer token gate (when API_KEY is set).
    9.  Retry – transient upstream errors are retried; non-transient errors are not.
   10.  Tool calling – prompt-injected tool calls; tools/tool_choice are NOT forwarded
        to the upstream; tool results are folded into user messages (streaming, multi-turn).
   11.  JSON parser – robust 4-stage extraction (fence variants, trailing prose,
        Mistral newlines, unknown type field).
   12.  Role alternation – consecutive same-role messages are merged; system/developer
        messages are folded into the next user message (upstream only accepts
        'user' and 'assistant' roles).
   13.  Model-specific payload – maxCompletionTokens only for gpt-* models.
"""

import asyncio
import json
import unittest.mock
import pytest
import respx
import httpx
from pathlib import Path
from fastapi.testclient import TestClient
from typing import Dict, Any

import academic_ai_bridge.main as _main

# Set env-based credentials for all tests
_main.CLIENT_ID = "test-client-id"
_main.CLIENT_SECRET = "test-secret"
_main.API_KEY = ""  # disable the bearer-token gate for all non-auth tests


from academic_ai_bridge.main import (  # noqa: E402
    app,
    TARGET_URL,
    MODELS_URL,
    UpstreamResponse,
    _parse_tool_calls_from_content,
    _normalize_roles,
    _merge_consecutive_roles,
    Message,
)

CLIENT = TestClient(app)

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

MINIMAL_REQUEST: Dict[str, Any] = {
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "Hello"}],
}

UNIVERSITY_RESPONSE: Dict[str, Any] = {
    "data": {
        "content": "Hi there!",
        "finishReason": "stop",
        "usage": {"promptTokens": 191, "completionTokens": 5, "totalTokens": 196},
    }
}

TOOL_DEFINITION: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a location",
        "parameters": {
            "type": "object",
            "properties": {"location": {"type": "string"}},
            "required": ["location"],
        },
    },
}

UNIVERSITY_TOOL_CALL_RESPONSE: Dict[str, Any] = {
    "data": {
        "toolCalls": [
            {
                "id": "call_abc123",
                "function": {
                    "name": "get_weather",
                    "arguments": '{"location": "Vienna"}',
                },
            }
        ],
        "usage": {"promptTokens": 50, "completionTokens": 10, "totalTokens": 60},
    }
}

# ---------------------------------------------------------------------------
# 1. Happy path
# ---------------------------------------------------------------------------


@respx.mock
def test_happy_path_maps_schema():
    """University response is correctly translated to OpenAI schema."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 200
    body = resp.json()
    assert body["choices"][0]["message"] == {
        "role": "assistant",
        "content": "Hi there!",
    }
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"] == {
        "prompt_tokens": 191,
        "completion_tokens": 5,
        "total_tokens": 196,
    }


# ---------------------------------------------------------------------------
# 2. Optional fields absent in university response
# ---------------------------------------------------------------------------


@respx.mock
def test_missing_optional_fields_use_defaults():
    """An omitted finish reason defaults without inventing usage counters."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json={"data": {"content": "OK", "usage": {}}})
    )

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 200
    body = resp.json()
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"] == {}


# ---------------------------------------------------------------------------
# 3. Upstream credentials are forwarded from env vars
# ---------------------------------------------------------------------------


@respx.mock
def test_env_credentials_forwarded_to_upstream():
    """Env-loaded CLIENT_ID and CLIENT_SECRET are forwarded to the upstream API
    as custom X-CLIENT-ID and X-CLIENT-SECRET headers."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    sent = route.calls.last.request.headers
    assert sent["x-client-id"] == "test-client-id"
    assert sent["x-client-secret"] == "test-secret"


@respx.mock
def test_payload_forwarded():
    """model, messages, and temperature are forwarded to the upstream API."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "temperature": 0.3},
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent["model"] == "gpt-4o"
    assert sent["messages"] == [{"role": "user", "content": "Hello"}]
    assert sent["temperature"] == 0.3


@respx.mock
def test_unset_parameters_are_omitted_from_upstream_payload():
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    with unittest.mock.patch.dict(
        "os.environ", {"AAI_BRIDGE_MAX_COMPLETION_TOKENS": ""}
    ):
        response = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert response.status_code == 200
    sent = json.loads(route.calls.last.request.content)
    assert "temperature" not in sent
    assert "reasoningEffort" not in sent
    assert "maxCompletionTokens" not in sent


@respx.mock
def test_explicit_reasoning_effort_is_forwarded():
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    response = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "model": "gpt-5", "reasoning_effort": "high"},
    )

    assert response.status_code == 200
    sent = json.loads(route.calls.last.request.content)
    assert sent["reasoningEffort"] == "high"


# ---------------------------------------------------------------------------
# 4. Upstream 4xx → same status code
# ---------------------------------------------------------------------------


@respx.mock
def test_upstream_401_raises_401():
    """An upstream 401 that persists through all retries is propagated as HTTP 401."""
    # Need 3 consecutive 401s to exhaust retries
    responses = iter(
        [
            httpx.Response(401, text="Unauthorized"),
            httpx.Response(401, text="Unauthorized"),
            httpx.Response(401, text="Unauthorized"),
        ]
    )

    async def _no_sleep(_delay):
        pass

    respx.post(TARGET_URL).mock(side_effect=lambda req: next(responses))

    with unittest.mock.patch.object(asyncio, "sleep", _no_sleep):
        resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 401
    assert resp.text == "Unauthorized"


@respx.mock
def test_upstream_403_raises_403():
    """An upstream 403 (forbidden) is propagated immediately without retry."""
    respx.post(TARGET_URL).mock(return_value=httpx.Response(403, text="Forbidden"))

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# 5. Upstream 5xx → same status code
# ---------------------------------------------------------------------------


@respx.mock
def test_upstream_503_raises_503():
    """An upstream 503 that persists through all retries is propagated as HTTP 503."""
    responses = iter(
        [
            httpx.Response(503, text="Service Unavailable"),
            httpx.Response(503, text="Service Unavailable"),
            httpx.Response(503, text="Service Unavailable"),
        ]
    )

    async def _no_sleep(_delay):
        pass

    respx.post(TARGET_URL).mock(side_effect=lambda req: next(responses))

    with unittest.mock.patch.object(asyncio, "sleep", _no_sleep):
        resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 503


# ---------------------------------------------------------------------------
# 6. Network error → 502
# ---------------------------------------------------------------------------


@respx.mock
def test_network_error_raises_502():
    """A network-level upstream error becomes HTTP 502."""
    respx.post(TARGET_URL).mock(side_effect=httpx.ConnectError("unreachable"))

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 502


# ---------------------------------------------------------------------------
# 7. Request validation
# ---------------------------------------------------------------------------


def test_missing_messages_returns_422():
    """Omitting the required 'messages' field returns HTTP 422."""
    resp = CLIENT.post("/v1/chat/completions", json={"model": "gpt-4o"})
    assert resp.status_code == 422


def test_missing_model_returns_422():
    """Omitting the required 'model' field returns HTTP 422."""
    resp = CLIENT.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# 8. Auth — bearer token gate
# ---------------------------------------------------------------------------


def test_no_bearer_token_when_no_api_key_accepted():
    """When ACADEMIC_BRIDGE_API_KEY is unset, requests without a token succeed."""
    with unittest.mock.patch.object(_main, "API_KEY", ""):
        with respx.mock:
            respx.post(TARGET_URL).mock(
                return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
            )
            resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)
    assert resp.status_code == 200


def test_valid_bearer_token_accepted():
    """A correct bearer token passes the gate when API_KEY is set."""
    with unittest.mock.patch.object(_main, "API_KEY", "secret"):
        with respx.mock:
            respx.post(TARGET_URL).mock(
                return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
            )
            resp = CLIENT.post(
                "/v1/chat/completions",
                json=MINIMAL_REQUEST,
                headers={"Authorization": "Bearer secret"},
            )
    assert resp.status_code == 200


def test_invalid_bearer_token_returns_401():
    """A wrong bearer token is rejected with HTTP 401."""
    with unittest.mock.patch.object(_main, "API_KEY", "correct-key"):
        resp = CLIENT.post(
            "/v1/chat/completions",
            json=MINIMAL_REQUEST,
            headers={"Authorization": "Bearer wrong-key"},
        )
    assert resp.status_code == 401


def test_missing_bearer_token_when_api_key_set_returns_401():
    """Omitting the bearer token when API_KEY is set returns HTTP 401."""
    with unittest.mock.patch.object(_main, "API_KEY", "required-key"):
        resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# 9. Retry behaviour
# ---------------------------------------------------------------------------


@respx.mock
def test_retry_succeeds_after_transient_401():
    """A single upstream 401 is retried; success on the second attempt returns 200."""
    responses = iter(
        [
            httpx.Response(401, text="Rate limited"),
            httpx.Response(200, json=UNIVERSITY_RESPONSE),
        ]
    )

    async def _no_sleep(_delay):
        pass

    respx.post(TARGET_URL).mock(side_effect=lambda req: next(responses))

    with unittest.mock.patch.object(asyncio, "sleep", _no_sleep):
        resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 200
    assert resp.json()["choices"][0]["message"]["content"] == "Hi there!"


@respx.mock
def test_non_retryable_400_surfaces_immediately():
    """A 400 Bad Request is not retried and surfaces immediately."""
    call_count = [0]

    def _once(req):
        call_count[0] += 1
        return httpx.Response(400, text="Bad Request")

    respx.post(TARGET_URL).mock(side_effect=_once)

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 400
    assert call_count[0] == 1  # no retry


TEMPERATURE_REASONING_CONFLICT_RESPONSE: Dict[str, Any] = json.loads(
    (
        Path(__file__).parent / "fixtures" / "profiles" / "oeaw" / "chat_error_400.json"
    ).read_text()
)


@respx.mock
def test_temperature_reasoning_conflict_retried_only_with_opt_in():
    """Reasoning models (e.g. claude-opus-4-6) reject 'temperature' when
    reasoningEffort is omitted; the bridge should drop temperature and retry
    once rather than surfacing the 400 to the client."""
    responses = iter(
        [
            httpx.Response(400, json=TEMPERATURE_REASONING_CONFLICT_RESPONSE),
            httpx.Response(200, json=UNIVERSITY_RESPONSE),
        ]
    )
    route = respx.post(TARGET_URL).mock(side_effect=lambda req: next(responses))

    resp = CLIENT.post(
        "/v1/chat/completions",
        json={
            **MINIMAL_REQUEST,
            "model": "future-reasoning-model",
            "temperature": 0.7,
        },
        headers={"X-Bridge-Allow-Param-Fallback": "1"},
    )

    assert resp.status_code == 200
    assert resp.json()["choices"][0]["message"]["content"] == "Hi there!"
    assert route.call_count == 2
    first_sent = json.loads(route.calls[0].request.content)
    retry_sent = json.loads(route.calls[1].request.content)
    assert "temperature" in first_sent
    assert "temperature" not in retry_sent


@respx.mock
def test_temperature_conflict_is_not_retried_without_opt_in():
    """Without explicit permission, the original upstream 400 is returned."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(400, json=TEMPERATURE_REASONING_CONFLICT_RESPONSE)
    )

    response = CLIENT.post(
        "/v1/chat/completions",
        json={
            **MINIMAL_REQUEST,
            "model": "future-reasoning-model",
            "temperature": 0.7,
        },
    )

    assert response.status_code == 400
    assert response.json() == TEMPERATURE_REASONING_CONFLICT_RESPONSE
    assert route.call_count == 1


@respx.mock
def test_raw_mode_reports_sent_payload_and_unmodified_upstream_response():
    raw_upstream_response = {
        **UNIVERSITY_RESPONSE,
        "id": "upstream-id",
        "model": "upstream-model",
    }
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=raw_upstream_response)
    )

    response = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "temperature": 0.25},
        headers={"X-Bridge-Raw": "1"},
    )

    assert response.status_code == 200
    assert response.headers["x-bridge-version"] == _main.BRIDGE_VERSION
    assert response.headers["x-bridge-profile"] == "oeaw"
    raw = response.json()["x_upstream"]
    sent = json.loads(route.calls.last.request.content)
    assert raw["request"] == sent
    assert raw["response"] == raw_upstream_response
    assert raw["url"] == TARGET_URL
    assert raw["status"] == 200
    assert response.json()["id"] == "upstream-id"
    assert response.json()["model"] == "upstream-model"
    assert "X-Client-ID" not in json.dumps(raw)
    assert "X-Client-Secret" not in json.dumps(raw)


@respx.mock
def test_missing_required_upstream_field_returns_schema_mismatch_502():
    raw_response = {"data": {"usage": {"promptTokens": 2}}}
    respx.post(TARGET_URL).mock(return_value=httpx.Response(200, json=raw_response))

    response = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert response.status_code == 502
    assert response.json()["error"] == "upstream_schema_mismatch"
    assert response.json()["raw"] == raw_response


@respx.mock
def test_missing_upstream_usage_returns_schema_mismatch_502():
    raw_response = {"data": {"content": "No usage field"}}
    respx.post(TARGET_URL).mock(return_value=httpx.Response(200, json=raw_response))

    response = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert response.status_code == 502
    assert response.json()["error"] == "upstream_schema_mismatch"
    assert response.json()["raw"] == raw_response


@respx.mock
def test_invalid_upstream_json_returns_schema_mismatch_502():
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(
            200, content=b"{not json", headers={"content-type": "application/json"}
        )
    )

    response = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert response.status_code == 502
    assert response.json()["error"] == "upstream_schema_mismatch"
    assert response.json()["raw"] == {"body": "{not json"}


@respx.mock
def test_usage_preserves_all_upstream_token_counters():
    raw_usage = {
        "promptTokens": 10,
        "completionTokens": 5,
        "reasoningTokens": 2,
        "promptTokensDetails": {"cachedTokens": 4},
    }
    response_body = {"data": {"content": "Done", "usage": raw_usage}}
    respx.post(TARGET_URL).mock(return_value=httpx.Response(200, json=response_body))

    response = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert response.status_code == 200
    assert response.json()["usage"] == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "reasoning_tokens": 2,
        "prompt_tokens_details": {"cached_tokens": 4},
    }


@respx.mock
def test_raw_mode_marks_unparseable_tool_call():
    upstream_response = {"data": {"content": '{"tool_calls": invalid}', "usage": {}}}
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=upstream_response)
    )

    response = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "tools": [TOOL_DEFINITION]},
        headers={"X-Bridge-Raw": "1"},
    )

    assert response.status_code == 200
    assert response.json()["x_upstream"]["tool_parse_error"]
    assert response.headers["x-bridge-tool-prompt-version"] == "v1"


@pytest.mark.parametrize("fixture_name", ["chat_success.json", "chat_tool.json"])
def test_oeaw_contract_fixtures_validate(fixture_name):
    fixture_path = (
        Path(__file__).parent / "fixtures" / "profiles" / "oeaw" / fixture_name
    )
    UpstreamResponse.model_validate(json.loads(fixture_path.read_text()))


@respx.mock
def test_bridge_info_includes_profile_capabilities_and_models():
    respx.get(MODELS_URL).mock(
        return_value=httpx.Response(
            200,
            json={"data": [{"modelName": "gpt-5"}, {"modelName": "gemini-2.5-pro"}]},
        )
    )

    response = CLIENT.get("/v1/bridge/info")

    assert response.status_code == 200
    assert response.headers["x-bridge-profile"] == "oeaw"
    info = response.json()
    assert info["profile"] == "oeaw"
    by_model = {model["id"]: model["capabilities"] for model in info["models"]}
    assert by_model["gpt-5"]["supports_max_completion_tokens"] is True
    assert by_model["gemini-2.5-pro"]["supports_reasoning_effort"] is False


def test_univie_profile_loads_with_endpoint_overrides(monkeypatch):
    monkeypatch.setenv("AAI_BRIDGE_BASE_URL", "https://univie.example")
    monkeypatch.setenv("AAI_BRIDGE_TARGET_URL", "https://univie.example/chat")
    monkeypatch.setenv("AAI_BRIDGE_MODELS_URL", "https://univie.example/models")

    profile = _main._load_profile("univie")

    assert profile.name == "univie"
    assert profile.base_url == "https://univie.example"
    assert (
        profile.capabilities_for("unknown-model")["supports_reasoning_effort"] is False
    )
    assert profile.capabilities_for("gpt-5.2")["supports_temperature"] is False


@respx.mock
def test_client_max_completion_tokens_override_environment():
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    with unittest.mock.patch.dict(
        "os.environ", {"AAI_BRIDGE_MAX_COMPLETION_TOKENS": "8000"}
    ):
        response = CLIENT.post(
            "/v1/chat/completions",
            json={**MINIMAL_REQUEST, "model": "gpt-5", "max_completion_tokens": 512},
            headers={"X-Bridge-Raw": "1"},
        )

    assert response.status_code == 200
    sent = json.loads(route.calls.last.request.content)
    assert sent["maxCompletionTokens"] == 512
    assert response.json()["x_upstream"]["request"]["maxCompletionTokens"] == 512


@respx.mock
def test_unrelated_400_not_treated_as_temperature_conflict():
    """A 400 whose body doesn't mention temperature/reasoningEffort is not retried."""
    call_count = [0]

    def _once(req):
        call_count[0] += 1
        return httpx.Response(
            400, json={"meta": {"error": {"message": "invalid model"}}}
        )

    respx.post(TARGET_URL).mock(side_effect=_once)

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert resp.status_code == 400
    assert call_count[0] == 1


# ---------------------------------------------------------------------------
# 10. Tool calling
# ---------------------------------------------------------------------------


@respx.mock
def test_tool_call_response_schema():
    """Upstream toolCalls are translated to OpenAI tool_calls with finish_reason 'tool_calls'."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_TOOL_CALL_RESPONSE)
    )

    resp = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "tools": [TOOL_DEFINITION]},
    )

    assert resp.status_code == 200
    body = resp.json()
    choice = body["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] is None
    tc = choice["message"]["tool_calls"][0]
    assert tc["id"] == "call_abc123"
    assert tc["type"] == "function"
    assert tc["function"]["name"] == "get_weather"
    assert json.loads(tc["function"]["arguments"]) == {"location": "Vienna"}


@respx.mock
def test_tool_call_response_snake_case_key():
    """Upstream tool_calls (snake_case) is accepted as well as toolCalls (camelCase)."""
    snake_response: Dict[str, Any] = {
        "data": {
            "tool_calls": [
                {
                    "id": "call_xyz",
                    "function": {
                        "name": "get_weather",
                        "arguments": '{"location": "Graz"}',
                    },
                }
            ],
            "usage": {},
        }
    }
    respx.post(TARGET_URL).mock(return_value=httpx.Response(200, json=snake_response))

    resp = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "tools": [TOOL_DEFINITION]},
    )

    assert resp.status_code == 200
    choice = resp.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "get_weather"


@respx.mock
def test_tools_not_forwarded_to_upstream():
    """Tool definitions and tool_choice are NOT forwarded — they are prompt-injected."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_TOOL_CALL_RESPONSE)
    )

    CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "tools": [TOOL_DEFINITION], "tool_choice": "auto"},
    )

    sent = json.loads(route.calls.last.request.content)
    assert "tools" not in sent
    assert "tool_choice" not in sent


@respx.mock
def test_tool_result_message_folded_into_user():
    """A tool-result follow-up (role=tool) is folded into a user message for the upstream."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    messages: list[Dict[str, Any]] = [
        {"role": "user", "content": "What's the weather in Vienna?"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_abc123",
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "arguments": '{"location": "Vienna"}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_abc123",
            "content": "Sunny, 22°C",
        },
    ]

    CLIENT.post(
        "/v1/chat/completions",
        json={"model": "gpt-4o", "messages": messages, "tools": [TOOL_DEFINITION]},
    )

    sent = json.loads(route.calls.last.request.content)
    roles = [m["role"] for m in sent["messages"]]
    # upstream only receives 'user' and 'assistant' — no 'tool' role
    assert "tool" not in roles
    # tool result must appear in a user message
    user_contents = " ".join(
        m["content"] for m in sent["messages"] if m["role"] == "user"
    )
    assert "Sunny, 22°C" in user_contents


@respx.mock
def test_streaming_tool_call_no_think_wrapper():
    """Streaming tool-call response emits tool_calls delta without a <think> wrapper."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_TOOL_CALL_RESPONSE)
    )

    resp = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "stream": True, "tools": [TOOL_DEFINITION]},
        headers={"X-Bridge-Raw": "1"},
    )

    assert resp.status_code == 200
    raw = resp.text

    assert "<think>" not in raw

    events = [
        json.loads(line[len("data: ") :])
        for line in raw.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]

    tool_delta = next(
        (e for e in events if e["choices"][0]["delta"].get("tool_calls")), None
    )
    assert tool_delta is not None, "Expected a tool_calls delta event"
    tc = tool_delta["choices"][0]["delta"]["tool_calls"][0]
    assert tc["function"]["name"] == "get_weather"

    finish_event = next(
        (e for e in events if e["choices"][0]["finish_reason"] == "tool_calls"), None
    )
    assert finish_event is not None
    assert finish_event["x_upstream"]["response"] == UNIVERSITY_TOOL_CALL_RESPONSE
    assert finish_event["usage"]["total_tokens"] == 60


# ---------------------------------------------------------------------------
# 11. JSON parser — robust 4-stage extraction
# ---------------------------------------------------------------------------


def _make_tool_content(extra_type: str | None = None) -> str:
    """Build a fenced tool-call block, optionally with a non-standard type field."""
    tc: Dict[str, Any] = {"name": "get_weather", "arguments": {"location": "Vienna"}}
    if extra_type is not None:
        tc["type"] = extra_type
    return "```json\n{}\n```".format(json.dumps({"tool_calls": [tc]}))


def test_json_parser_standard_fence():
    """Standard ```json fence is parsed correctly."""
    content = _make_tool_content()
    calls, cleaned = _parse_tool_calls_from_content(content)
    assert calls is not None
    assert calls[0]["function"]["name"] == "get_weather"
    assert cleaned == ""


def test_json_parser_non_json_fence_tag():
    """Fence with a non-json tag (e.g. ```python) is also accepted."""
    inner = json.dumps(
        {"tool_calls": [{"name": "get_weather", "arguments": {"location": "Graz"}}]}
    )
    content = f"```python\n{inner}\n```"
    calls, cleaned = _parse_tool_calls_from_content(content)
    assert calls is not None
    assert calls[0]["function"]["name"] == "get_weather"


def test_json_parser_no_fence():
    """Raw JSON without fences is extracted via balanced-brace scan."""
    inner = json.dumps(
        {"tool_calls": [{"name": "get_weather", "arguments": {"location": "Linz"}}]}
    )
    calls, _ = _parse_tool_calls_from_content(inner)
    assert calls is not None
    assert calls[0]["function"]["name"] == "get_weather"


def test_json_parser_trailing_prose():
    """JSON followed by trailing text is still extracted correctly."""
    inner = json.dumps({"tool_calls": [{"name": "get_weather", "arguments": {}}]})
    content = inner + "\n\nI will now call the tool."
    calls, _ = _parse_tool_calls_from_content(content)
    assert calls is not None


def test_json_parser_mistral_literal_newlines():
    """Mistral sometimes embeds literal newlines inside JSON strings; parser fixes them."""
    # Build JSON with a literal newline inside an argument value
    raw = '{"tool_calls": [{"name": "get_weather", "arguments": {"location": "Vi\nenna"}}]}'
    content = f"```json\n{raw}\n```"
    calls, _ = _parse_tool_calls_from_content(content)
    assert calls is not None
    assert calls[0]["function"]["name"] == "get_weather"


def test_json_parser_unknown_type_field_accepted():
    """Tool entries with non-standard 'type' (e.g. 'bash') are still accepted."""
    content = _make_tool_content(extra_type="bash")
    calls, _ = _parse_tool_calls_from_content(content)
    assert calls is not None
    assert calls[0]["function"]["name"] == "get_weather"


def test_json_parser_no_tool_calls_returns_none():
    """Content without a tool_calls key returns (None, original_content)."""
    content = "Here is the weather: 18°C, sunny."
    calls, returned = _parse_tool_calls_from_content(content)
    assert calls is None
    assert returned == content


def test_json_parser_text_before_and_after_fence():
    """Text outside the fence is returned as cleaned_content."""
    inner = json.dumps({"tool_calls": [{"name": "get_weather", "arguments": {}}]})
    content = f"Sure thing!\n```json\n{inner}\n```\nDone."
    calls, cleaned = _parse_tool_calls_from_content(content)
    assert calls is not None
    assert "Sure thing!" in cleaned
    assert "Done." in cleaned
    assert "tool_calls" not in cleaned


# ---------------------------------------------------------------------------
# 12. Role alternation
# ---------------------------------------------------------------------------


def test_merge_consecutive_roles_joins_same_role():
    """Adjacent messages with the same role are merged with \\n\\n."""
    messages = [
        {"role": "user", "content": "Part 1"},
        {"role": "user", "content": "Part 2"},
        {"role": "assistant", "content": "Answer"},
    ]
    result = _merge_consecutive_roles(messages)
    assert len(result) == 2
    assert result[0]["content"] == "Part 1\n\nPart 2"
    assert result[1]["content"] == "Answer"


def test_merge_consecutive_roles_no_change_when_alternating():
    """Properly alternating messages are returned unchanged."""
    messages = [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello"},
        {"role": "user", "content": "Bye"},
    ]
    result = _merge_consecutive_roles(messages)
    assert result == messages


def test_normalize_roles_merges_consecutive():
    """Two consecutive user messages after translation are merged."""
    msgs = [
        Message(role="system", content="You are helpful."),
        Message(role="user", content="Q1"),
        Message(role="user", content="Q2"),
    ]
    out = _normalize_roles(msgs)
    # system is folded into the first user; then two user msgs merged
    assert len(out) == 1
    assert out[0]["role"] == "user"
    assert "Q1" in out[0]["content"]
    assert "Q2" in out[0]["content"]


@respx.mock
def test_translate_messages_merges_consecutive_for_upstream():
    """_translate_messages_for_upstream merges adjacent user messages before sending."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    # Two consecutive user messages — upstream must receive only one
    messages = [
        {"role": "user", "content": "First"},
        {"role": "user", "content": "Second"},
    ]
    CLIENT.post(
        "/v1/chat/completions",
        json={"model": "gpt-4o", "messages": messages, "tools": [TOOL_DEFINITION]},
    )

    sent = json.loads(route.calls.last.request.content)
    # After merge there must be no adjacent user messages
    for i in range(len(sent["messages"]) - 1):
        assert not (
            sent["messages"][i]["role"] == sent["messages"][i + 1]["role"] == "user"
        ), "Adjacent user messages found after translation"


# ---------------------------------------------------------------------------
# 13. Model-specific payload filter
# ---------------------------------------------------------------------------


@respx.mock
def test_gpt_model_sends_max_completion_tokens_when_env_set():
    """maxCompletionTokens is included for gpt-* models when the env var is set."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    with unittest.mock.patch.dict(
        "os.environ",
        {"AAI_BRIDGE_MAX_COMPLETION_TOKENS": "8000"},  # was ACADEMIC_BRIDGE_…
    ):
        CLIENT.post(
            "/v1/chat/completions",
            json={**MINIMAL_REQUEST, "model": "gpt-5"},
        )

    sent = json.loads(route.calls.last.request.content)
    assert sent.get("maxCompletionTokens") == 8000


@respx.mock
def test_mistral_model_does_not_send_max_completion_tokens():
    """maxCompletionTokens is NOT included for Mistral models."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    with unittest.mock.patch.dict(
        "os.environ",
        {"AAI_BRIDGE_MAX_COMPLETION_TOKENS": "8000"},  # was ACADEMIC_BRIDGE_…
    ):
        CLIENT.post(
            "/v1/chat/completions",
            json={**MINIMAL_REQUEST, "model": "Mistral-Large-3"},
        )

    sent = json.loads(route.calls.last.request.content)
    assert "maxCompletionTokens" not in sent


def test_univie_profile_defaults_to_u_ai_endpoint(monkeypatch):
    for name in (
        "AAI_BRIDGE_BASE_URL",
        "AAI_BRIDGE_TARGET_URL",
        "AAI_BRIDGE_MODELS_URL",
    ):
        monkeypatch.delenv(name, raising=False)

    profile = _main._load_profile("univie")

    assert profile.base_url == "https://univie-api.academic-ai.at"
    assert profile.capabilities_for("claude-opus-4-6")["supports_temperature"] is False
    assert profile.capabilities_for("gpt-4o")["supports_max_completion_tokens"] is False


@respx.mock
@pytest.mark.parametrize(
    ("upstream", "expected"),
    [("STOP", "stop"), ("MAX_TOKENS", "length"), ("length", "length"), (None, "stop")],
)
def test_finish_reason_is_normalized(upstream, expected):
    data = {**UNIVERSITY_RESPONSE["data"]}
    if upstream is None:
        data.pop("finishReason", None)
    else:
        data["finishReason"] = upstream
    respx.post(TARGET_URL).mock(return_value=httpx.Response(200, json={"data": data}))

    response = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)

    assert response.json()["choices"][0]["finish_reason"] == expected
