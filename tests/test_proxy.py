# SPDX-FileCopyrightText: 2026 Dietrich Liko <Dietrich.Liko@oeaw.ac.at>, Marietta Blau Institute, Austrian Academy of Sciences
# SPDX-License-Identifier: MIT

"""
Tests for mbi_academic_ai_bridge.main

Strategy
--------
- Use FastAPI's built-in TestClient (synchronous, runs the ASGI app in-process).
- Mock outbound httpx calls with respx so the real university API is never contacted.
- Cover:
    1. Happy path – full schema translation from university response → OpenAI response.
    2. Optional fields – finishReason and usage absent in university response.
    3. Credential forwarding – caller-supplied X-Client-ID/Secret reach the upstream.
    4. Multiple users – different credentials are forwarded independently.
    5. Upstream 4xx – HTTPStatusError is mapped to the same HTTP status code.
    6. Upstream 5xx – same mapping.
    7. Network error – unexpected exception becomes HTTP 500.
    8. Request validation – missing required fields returns HTTP 422.
    9. Auth – missing X-Client-ID or X-Client-Secret returns HTTP 401.
   10. Credential formats – separate headers, extended bearer token (with/without API key).
"""

import json
import unittest.mock
import respx
import httpx
from fastapi.testclient import TestClient
from typing import Dict, Any

from academic_ai_bridge.main import app, TARGET_URL

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

CLIENT = TestClient(app)


def creds(
    client_id: str = "user-id", client_secret: str = "user-secret"
) -> Dict[str, str]:
    """Return header dict with university credentials."""
    return {"X-Client-ID": client_id, "X-Client-Secret": client_secret}
    return {"X-Client-ID": client_id, "X-Client-Secret": client_secret}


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

# ---------------------------------------------------------------------------
# 1. Happy path
# ---------------------------------------------------------------------------


@respx.mock
def test_happy_path_maps_schema():
    """University response is correctly translated to OpenAI schema."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST, headers=creds())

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
    """finishReason defaults to 'stop' and usage defaults to {} when absent."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json={"data": {"content": "OK"}})
    )

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST, headers=creds())

    assert resp.status_code == 200
    body = resp.json()
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"] == {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }


# ---------------------------------------------------------------------------
# 3. Caller credentials are forwarded to the upstream
# ---------------------------------------------------------------------------


@respx.mock
def test_credentials_forwarded():
    """X-Client-ID and X-Client-Secret supplied by the caller reach the university API."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    CLIENT.post(
        "/v1/chat/completions",
        json=MINIMAL_REQUEST,
        headers=creds("my-id", "my-secret"),
    )

    sent = route.calls.last.request.headers
    assert sent["x-client-id"] == "my-id"
    assert sent["x-client-secret"] == "my-secret"


# ---------------------------------------------------------------------------
# 4. Multi-user – different callers forward their own credentials independently
# ---------------------------------------------------------------------------


@respx.mock
def test_multiple_users_forward_own_credentials():
    """Each caller's credentials are forwarded independently — no cross-contamination."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    for user_id, user_secret in [
        ("alice-id", "alice-secret"),
        ("bob-id", "bob-secret"),
    ]:
        CLIENT.post(
            "/v1/chat/completions",
            json=MINIMAL_REQUEST,
            headers=creds(user_id, user_secret),
        )
        sent = route.calls.last.request.headers
        assert sent["x-client-id"] == user_id
        assert sent["x-client-secret"] == user_secret


# ---------------------------------------------------------------------------
# 5. Payload is forwarded verbatim
# ---------------------------------------------------------------------------


@respx.mock
def test_payload_forwarded():
    """model, messages, and temperature are forwarded to the upstream API."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "temperature": 0.3},
        headers=creds(),
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent["model"] == "gpt-4o"
    assert sent["messages"] == [{"role": "user", "content": "Hello"}]
    assert sent["temperature"] == 0.3


# ---------------------------------------------------------------------------
# 6. Upstream 4xx → same status code
# ---------------------------------------------------------------------------


@respx.mock
def test_upstream_401_raises_401():
    """An upstream 401 (bad credentials) is propagated as HTTP 401."""
    respx.post(TARGET_URL).mock(return_value=httpx.Response(401, text="Unauthorized"))

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST, headers=creds())

    assert resp.status_code == 401
    assert "University API error" in resp.json()["detail"]


@respx.mock
def test_upstream_403_raises_403():
    """An upstream 403 (forbidden) is propagated as HTTP 403."""
    respx.post(TARGET_URL).mock(return_value=httpx.Response(403, text="Forbidden"))

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST, headers=creds())

    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# 7. Upstream 5xx → same status code
# ---------------------------------------------------------------------------


@respx.mock
def test_upstream_503_raises_503():
    """An upstream 503 is propagated as HTTP 503."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(503, text="Service Unavailable")
    )

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST, headers=creds())

    assert resp.status_code == 503


# ---------------------------------------------------------------------------
# 8. Network / unexpected error → 500
# ---------------------------------------------------------------------------


@respx.mock
def test_network_error_raises_500():
    """A network-level error (e.g. DNS failure) becomes HTTP 500."""
    respx.post(TARGET_URL).mock(side_effect=httpx.ConnectError("unreachable"))

    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST, headers=creds())

    assert resp.status_code == 500


# ---------------------------------------------------------------------------
# 9. Request / header validation
# ---------------------------------------------------------------------------


def test_missing_messages_returns_422():
    """Omitting the required 'messages' field returns HTTP 422."""
    resp = CLIENT.post(
        "/v1/chat/completions", json={"model": "gpt-4o"}, headers=creds()
    )
    assert resp.status_code == 422


def test_missing_model_returns_422():
    """Omitting the required 'model' field returns HTTP 422."""
    resp = CLIENT.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hi"}]},
        headers=creds(),
    )
    assert resp.status_code == 422


def test_missing_client_id_returns_401():
    """Omitting X-Client-ID returns HTTP 401 (missing credentials)."""
    resp = CLIENT.post(
        "/v1/chat/completions",
        json=MINIMAL_REQUEST,
        headers={"X-Client-Secret": "some-secret"},
    )
    assert resp.status_code == 401


def test_missing_client_secret_returns_401():
    """Omitting X-Client-Secret returns HTTP 401 (missing credentials)."""
    resp = CLIENT.post(
        "/v1/chat/completions",
        json=MINIMAL_REQUEST,
        headers={"X-Client-ID": "some-id"},
    )
    assert resp.status_code == 401


def test_missing_both_credentials_returns_401():
    """Omitting both credential headers returns HTTP 401."""
    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# 10. Credential formats
# ---------------------------------------------------------------------------


@respx.mock
def test_credentials_via_separate_headers():
    """Format 1: X-Client-ID and X-Client-Secret headers are forwarded upstream."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    CLIENT.post(
        "/v1/chat/completions",
        json=MINIMAL_REQUEST,
        headers={"X-Client-ID": "hdr-id", "X-Client-Secret": "hdr-secret"},
    )

    sent = route.calls.last.request.headers
    assert sent["x-client-id"] == "hdr-id"
    assert sent["x-client-secret"] == "hdr-secret"


@respx.mock
def test_credentials_via_extended_bearer_token_with_api_key():
    """Format 2a: credentials embedded in bearer token with an API key segment."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    import academic_ai_bridge.main as main_module  # type: ignore[import]

    with unittest.mock.patch.object(main_module, "API_KEY", "gateway-key"):
        resp = CLIENT.post(
            "/v1/chat/completions",
            json=MINIMAL_REQUEST,
            headers={"Authorization": "Bearer gateway-key;ID:tok-id;SECRET:tok-secret"},
        )

    assert resp.status_code == 200
    sent = route.calls.last.request.headers
    assert sent["x-client-id"] == "tok-id"
    assert sent["x-client-secret"] == "tok-secret"


@respx.mock
def test_credentials_via_extended_bearer_token_without_api_key():
    """Format 2b: credentials embedded in bearer token with no API key prefix."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    resp = CLIENT.post(
        "/v1/chat/completions",
        json=MINIMAL_REQUEST,
        headers={"Authorization": "Bearer ID:tok-id;SECRET:tok-secret"},
    )

    assert resp.status_code == 200
    sent = route.calls.last.request.headers
    assert sent["x-client-id"] == "tok-id"
    assert sent["x-client-secret"] == "tok-secret"


@respx.mock
def test_extended_bearer_token_wrong_api_key_returns_401():
    """Format 2 with a wrong API key segment is rejected with HTTP 401."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    import academic_ai_bridge.main as main_module  # type: ignore[import]

    with unittest.mock.patch.object(main_module, "API_KEY", "correct-key"):
        resp = CLIENT.post(
            "/v1/chat/completions",
            json=MINIMAL_REQUEST,
            headers={"Authorization": "Bearer wrong-key;ID:tok-id;SECRET:tok-secret"},
        )

    assert resp.status_code == 401


@respx.mock
def test_separate_headers_override_bearer_token_credentials():
    """X-Client-ID/Secret headers take precedence over bearer-token-embedded credentials."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_RESPONSE)
    )

    resp = CLIENT.post(
        "/v1/chat/completions",
        json=MINIMAL_REQUEST,
        headers={
            "Authorization": "Bearer ID:token-id;SECRET:token-secret",
            "X-Client-ID": "header-id",
            "X-Client-Secret": "header-secret",
        },
    )

    assert resp.status_code == 200
    sent = route.calls.last.request.headers
    assert sent["x-client-id"] == "header-id"
    assert sent["x-client-secret"] == "header-secret"


# ---------------------------------------------------------------------------
# 11. Tool calling
# ---------------------------------------------------------------------------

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


@respx.mock
def test_tool_call_response_schema():
    """Upstream toolCalls are translated to OpenAI tool_calls with finish_reason 'tool_calls'."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_TOOL_CALL_RESPONSE)
    )

    resp = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "tools": [TOOL_DEFINITION]},
        headers=creds(),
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
            ]
        }
    }
    respx.post(TARGET_URL).mock(return_value=httpx.Response(200, json=snake_response))

    resp = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "tools": [TOOL_DEFINITION]},
        headers=creds(),
    )

    assert resp.status_code == 200
    choice = resp.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "get_weather"


@respx.mock
def test_tools_forwarded_to_upstream():
    """Tool definitions and tool_choice are forwarded verbatim to the upstream API."""
    route = respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_TOOL_CALL_RESPONSE)
    )

    CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "tools": [TOOL_DEFINITION], "tool_choice": "auto"},
        headers=creds(),
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent["tools"][0]["function"]["name"] == "get_weather"
    assert sent["tool_choice"] == "auto"


@respx.mock
def test_tool_result_message_forwarded():
    """A tool-result follow-up (role=tool) is forwarded correctly to the upstream."""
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
        json={"model": "gpt-4o", "messages": messages},
        headers=creds(),
    )

    sent = json.loads(route.calls.last.request.content)
    tool_msg = sent["messages"][2]
    assert tool_msg["role"] == "tool"
    assert tool_msg["tool_call_id"] == "call_abc123"
    assert tool_msg["content"] == "Sunny, 22°C"


@respx.mock
def test_streaming_tool_call_no_think_wrapper():
    """Streaming tool-call response emits tool_calls delta without a <think> wrapper."""
    respx.post(TARGET_URL).mock(
        return_value=httpx.Response(200, json=UNIVERSITY_TOOL_CALL_RESPONSE)
    )

    resp = CLIENT.post(
        "/v1/chat/completions",
        json={**MINIMAL_REQUEST, "stream": True, "tools": [TOOL_DEFINITION]},
        headers=creds(),
    )

    assert resp.status_code == 200
    raw = resp.text

    # No <think> block when tools are in play
    assert "<think>" not in raw

    # Collect data events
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
