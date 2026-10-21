#!/usr/bin/env python3
"""Probe an upstream profile and compare its contracts with saved fixtures."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tomllib
from typing import Any

import httpx


ROOT = Path(__file__).resolve().parents[1]
PROFILE_DIR = ROOT / "src" / "academic_ai_bridge" / "profiles"
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "profiles"


def _shape(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__


def _save(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        default=os.getenv("AAI_BRIDGE_PROFILE", "oeaw"),
        help="Profile name (default: AAI_BRIDGE_PROFILE or oeaw)",
    )
    parser.add_argument(
        "--model",
        default=os.getenv("AAI_BRIDGE_PROBE_MODEL", "gpt-4o"),
        help="Small, inexpensive model to use for the chat probe",
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="Write the current models and chat responses as new fixtures",
    )
    args = parser.parse_args()

    profile_path = PROFILE_DIR / f"{args.profile}.toml"
    if not profile_path.is_file():
        parser.error(f"unknown profile: {args.profile}")
    profile = tomllib.loads(profile_path.read_text(encoding="utf-8"))
    base_url = os.getenv("AAI_BRIDGE_BASE_URL", profile["base_url"]).rstrip("/")
    if not base_url:
        parser.error(
            f"profile {args.profile!r} has no base URL; set AAI_BRIDGE_BASE_URL"
        )
    client_id = os.getenv("AAI_BRIDGE_CLIENT_ID")
    client_secret = os.getenv("AAI_BRIDGE_CLIENT_SECRET")
    if not client_id or not client_secret:
        parser.error("AAI_BRIDGE_CLIENT_ID and AAI_BRIDGE_CLIENT_SECRET are required")

    os.environ["AAI_BRIDGE_PROFILE"] = args.profile
    if base_url != profile["base_url"]:
        os.environ["AAI_BRIDGE_BASE_URL"] = base_url
    from academic_ai_bridge.main import UpstreamModelsResponse, UpstreamResponse

    headers = {"X-Client-ID": client_id, "X-Client-Secret": client_secret}
    models_url = os.getenv(
        "AAI_BRIDGE_MODELS_URL", f"{base_url}{profile['models_path']}"
    )
    chat_url = os.getenv("AAI_BRIDGE_TARGET_URL", f"{base_url}{profile['chat_path']}")
    with httpx.Client(timeout=90.0) as client:
        models_response = client.get(models_url, headers=headers)
        models_response.raise_for_status()
        models = models_response.json()
        validated_models = UpstreamModelsResponse.model_validate(models)

        chat_payload = {
            "model": args.model,
            "messages": [
                {
                    "role": "user",
                    "content": "Reply with the single word: probe",
                }
            ],
        }
        chat_response = client.post(chat_url, headers=headers, json=chat_payload)
        chat_response.raise_for_status()
        chat = chat_response.json()
        UpstreamResponse.model_validate(chat)

        tool_payload = {
            "model": args.model,
            "messages": [
                {
                    "role": "user",
                    "content": (
                        'Call the function lookup with query "probe". '
                        'Return only {"tool_calls":[{"name":"lookup",'
                        '"arguments":{"query":"probe"}}]}.'
                    ),
                }
            ],
        }
        tool_response = client.post(chat_url, headers=headers, json=tool_payload)
        tool_response.raise_for_status()
        tool_chat = tool_response.json()
        UpstreamResponse.model_validate(tool_chat)

        error_response = client.post(
            chat_url,
            headers=headers,
            json={**chat_payload, "model": "__bridge_probe_invalid_model__"},
        )
        try:
            error_body: Any = error_response.json()
        except ValueError:
            error_body = error_response.text

    fixtures = {
        "models.json": models,
        "chat_success.json": chat,
        "chat_tool.json": tool_chat,
        "chat_error_probe.json": {
            "status": error_response.status_code,
            "body": error_body,
        },
    }
    profile_fixtures = FIXTURE_DIR / args.profile
    if args.record:
        for filename, value in fixtures.items():
            _save(profile_fixtures / filename, value)
            print(f"Recorded {profile_fixtures / filename}")
        return 0

    failures = 0
    for filename, actual in fixtures.items():
        fixture_path = profile_fixtures / filename
        if not fixture_path.is_file():
            print(
                f"Missing fixture: {fixture_path}; run with --record", file=sys.stderr
            )
            failures += 1
            continue
        expected = json.loads(fixture_path.read_text(encoding="utf-8"))
        if filename == "models.json":
            matches = [model.modelName for model in validated_models.data] == [
                model.get("modelName") for model in expected.get("data", [])
            ]
        elif filename == "chat_error_probe.json":
            matches = actual.get("status") == expected.get("status") and _shape(
                actual.get("body")
            ) == _shape(expected.get("body"))
        else:
            matches = _shape(actual) == _shape(expected)
        if matches:
            print(f"OK: {filename}")
        else:
            print(
                f"Contract changed: {filename}; inspect and update with --record",
                file=sys.stderr,
            )
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
