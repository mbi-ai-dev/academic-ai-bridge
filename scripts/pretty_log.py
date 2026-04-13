#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Dietrich Liko <Dietrich.Liko@oeaw.ac.at>, Marietta Blau Institute, Austrian Academy of Sciences
# SPDX-License-Identifier: MIT
"""Pretty-print the JSON log output of academic-ai-bridge.

Pipe journalctl or podman-logs output through this script:

    journalctl --user -u academic-ai-bridge.service -f -o cat | python3 scripts/pretty_log.py
    podman logs -f academic-ai-bridge | python3 scripts/pretty_log.py

Non-JSON lines (e.g. uvicorn startup messages) are passed through unchanged.

Requires: pyyaml, rich  (pip install pyyaml rich)
"""

from __future__ import annotations

import json
import sys

import yaml  # type: ignore[import-untyped]
from rich.console import Console
from rich.markdown import Markdown
from rich.rule import Rule
from rich.text import Text

console = Console(highlight=False)

# ---------------------------------------------------------------------------
# YAML helpers — multiline strings as literal blocks
# ---------------------------------------------------------------------------


class _LiteralStr(str):
    pass


def _literal_representer(dumper: yaml.Dumper, data: _LiteralStr) -> yaml.Node:
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")


yaml.add_representer(_LiteralStr, _literal_representer)


def _prepare_yaml(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: _prepare_yaml(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_prepare_yaml(v) for v in obj]
    if isinstance(obj, str) and "\n" in obj:
        return _LiteralStr(obj)
    return obj


def _to_yaml(obj: object) -> str:
    return yaml.dump(
        _prepare_yaml(obj),
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    ).rstrip()


# ---------------------------------------------------------------------------
# Role colours for chat messages
# ---------------------------------------------------------------------------

_ROLE_STYLE = {
    "user": "bold cyan",
    "assistant": "bold green",
    "system": "bold yellow",
    "tool": "bold magenta",
}


def _print_message(msg: dict, indent: str = "  ") -> None:
    role = msg.get("role", "?")
    content = msg.get("content") or ""
    style = _ROLE_STYLE.get(role, "bold white")

    console.print(Text(f"{indent}[{role}]", style=style))
    if content.strip():
        # Indent each line of the markdown output
        with console.capture() as cap:
            console.print(Markdown(content), soft_wrap=False)
        for line in cap.get().splitlines():
            console.print(indent + "  " + line)
    # tool_calls
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function", {})
        console.print(
            Text(f"{indent}  tool_call ", style="dim")
            + Text(fn.get("name", "?"), style="bold")
            + Text(f"  {fn.get('arguments', '')}", style="dim"),
        )


def _print_messages(messages: list, indent: str = "  ") -> None:
    for msg in messages:
        if isinstance(msg, dict):
            _print_message(msg, indent)
        else:
            console.print(indent + str(msg))


# ---------------------------------------------------------------------------
# Generic value printer
# ---------------------------------------------------------------------------


def _print_value(key: str, v: object, indent: str = "  ") -> None:
    label = Text(f"{indent}{key}: ", style="dim")

    # Chat messages list — pretty-print role + Markdown content
    if key == "messages" and isinstance(v, list):
        console.print(label)
        _print_messages(v, indent + "  ")
        return

    # Single content string — render as Markdown
    if key == "content" and isinstance(v, str) and v.strip():
        console.print(label)
        with console.capture() as cap:
            console.print(Markdown(v), soft_wrap=False)
        for line in cap.get().splitlines():
            console.print(indent + "  " + line)
        return

    # Nested dict — recurse
    if isinstance(v, dict):
        console.print(label)
        for k2, v2 in v.items():
            _print_value(k2, v2, indent + "  ")
        return

    # Other lists / complex objects — YAML
    if isinstance(v, list):
        yaml_str = _to_yaml(v)
        console.print(label, end="")
        console.print(
            "\n" + "\n".join((indent + "  ") + line for line in yaml_str.splitlines()),
            style="dim white",
            no_wrap=True,
        )
        return

    # Scalar — use YAML's canonical representation for booleans/None
    if isinstance(v, bool) or v is None:
        console.print(label, yaml.dump(v).strip(), sep="")  # type: ignore[arg-type]
    else:
        console.print(label, str(v), sep="")


# ---------------------------------------------------------------------------
# Log record formatter
# ---------------------------------------------------------------------------

LEVEL_STYLE = {
    "DEBUG": "cyan",
    "INFO": "green",
    "WARNING": "yellow",
    "ERROR": "red",
    "CRITICAL": "magenta",
}

_HEADER_FIELDS = {"ts", "level", "msg", "event"}


def format_record(record: dict) -> None:
    ts = record.get("ts", "?")
    level = record.get("level", "INFO")
    msg = record.get("msg", "")
    event = record.get("event", msg)
    color = LEVEL_STYLE.get(level, "white")

    console.print(
        Text(ts, style="dim")
        + Text("  ")
        + Text(f"{level:<8}", style=f"bold {color}")
        + Text("  ")
        + Text(event, style="bold"),
    )

    for k, v in record.items():
        if k in _HEADER_FIELDS:
            continue
        _print_value(k, v)

    console.print(Rule(style="dim"))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    import io

    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    if isinstance(sys.stdin, io.TextIOWrapper):
        sys.stdin.reconfigure(line_buffering=True)
    for raw in sys.stdin:
        raw = raw.rstrip("\n")
        try:
            record = json.loads(raw)
        except json.JSONDecodeError:
            console.print(raw, style="dim")
            continue
        if not isinstance(record, dict):
            console.print(raw, style="dim")
            continue
        format_record(record)


if __name__ == "__main__":
    main()
