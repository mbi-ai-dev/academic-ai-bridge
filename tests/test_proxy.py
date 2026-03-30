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
    9. Auth – missing X-Client-ID or X-Client-Secret returns HTTP 422.
"""

import json
import respx
import httpx
from fastapi.testclient import TestClient

from academic_ai_bridge.main import app, TARGET_URL

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

CLIENT = TestClient(app)


def creds(client_id: str = "user-id", client_secret: str = "user-secret") -> dict:
    """Return header dict with university credentials."""
    return {"X-Client-ID": client_id, "X-Client-Secret": client_secret}


MINIMAL_REQUEST = {
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "Hello"}],
}

UNIVERSITY_RESPONSE = {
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


def test_missing_client_id_returns_422():
    """Omitting X-Client-ID returns HTTP 422 (FastAPI header validation)."""
    resp = CLIENT.post(
        "/v1/chat/completions",
        json=MINIMAL_REQUEST,
        headers={"X-Client-Secret": "some-secret"},
    )
    assert resp.status_code == 422


def test_missing_client_secret_returns_422():
    """Omitting X-Client-Secret returns HTTP 422 (FastAPI header validation)."""
    resp = CLIENT.post(
        "/v1/chat/completions",
        json=MINIMAL_REQUEST,
        headers={"X-Client-ID": "some-id"},
    )
    assert resp.status_code == 422


def test_missing_both_credentials_returns_422():
    """Omitting both credential headers returns HTTP 422."""
    resp = CLIENT.post("/v1/chat/completions", json=MINIMAL_REQUEST)
    assert resp.status_code == 422
