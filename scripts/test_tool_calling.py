#!/usr/bin/env python3
"""
Smoke test: does academic-ai-bridge correctly pass through tool/function
calling for each frontier model?

Usage:
    AAI_BRIDGE_API_KEY=your-key python3 test_tool_calling.py
"""

import os
import httpx  # pip install httpx --break-system-packages

BASE_URL = os.environ.get("BASE_URL", "https://aai-bridge.mbi-ai.dev/v1")
API_KEY = os.environ.get("AAI_BRIDGE_API_KEY", "")

MODELS = [
    "gpt-5.5",
    "claude-opus-4-6",
    "gemini-3.5-flash",
    "gemini-3.1-pro-preview",
]

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get current weather for a city",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "City name"},
                },
                "required": ["city"],
            },
        },
    }
]

PROMPT = "What's the weather like in Vienna right now? Use the tool to check."


def test_model(client, model):
    print(f"\n--- {model} ---")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "tools": TOOLS,
        "tool_choice": "auto",
        "reasoningEffort": "none",  # required by bridge validation when temperature is set
    }
    try:
        resp = client.post("/chat/completions", json=payload)
        resp.raise_for_status()
        data = resp.json()

        msg = data["choices"][0]["message"]
        tool_calls = msg.get("tool_calls")

        if tool_calls:
            for tc in tool_calls:
                fn = tc.get("function", {})
                print(f"  ✅ tool_call: {fn.get('name')}({fn.get('arguments')})")
        else:
            content = (msg.get("content") or "")[:200]
            print(f"  ⚠️  NO tool_call returned. content: {content!r}")
            if "get_weather" in content or "functions." in content:
                print(
                    "  ⚠️  Looks like a FAKE/inline tool call in text, not a real tool_calls field."
                )
    except httpx.HTTPStatusError as e:
        print(f"  ❌ HTTP {e.response.status_code}: {e.response.text[:300]}")
    except Exception as e:
        print(f"  ❌ ERROR: {e}")


def main():
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }
    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=60.0) as client:
        for model in MODELS:
            test_model(client, model)


if __name__ == "__main__":
    main()
