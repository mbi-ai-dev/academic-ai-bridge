#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Dietrich Liko <Dietrich.Liko@oeaw.ac.at>, Marietta Blau Institute, Austrian Academy of Sciences
# SPDX-License-Identifier: MIT
"""Pretty-print the JSON log output of academic-ai-bridge.

Pipe journalctl or podman-logs output through this script:

    journalctl -u academic-ai-bridge.service -f -o cat | python3 scripts/pretty_log.py
    podman logs -f academic-ai-bridge | python3 scripts/pretty_log.py

Non-JSON lines (e.g. uvicorn startup messages) are passed through unchanged.
"""

from __future__ import annotations

import json
import sys

LEVEL_COLORS = {
    "DEBUG": "\033[36m",  # cyan
    "INFO": "\033[32m",  # green
    "WARNING": "\033[33m",  # yellow
    "ERROR": "\033[31m",  # red
    "CRITICAL": "\033[35m",  # magenta
}
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"

# Fields printed on the header line; everything else goes below.
_HEADER_FIELDS = {"ts", "level", "msg", "event"}


def _color(level: str, text: str) -> str:
    return f"{LEVEL_COLORS.get(level, '')}{text}{RESET}"


def _format_value(v: object) -> str:
    if isinstance(v, (dict, list)):
        pretty = json.dumps(v, indent=2, ensure_ascii=False)
        return "\n" + "\n".join("      " + line for line in pretty.splitlines())
    return str(v)


def format_record(record: dict) -> str:
    ts = record.get("ts", "?")
    level = record.get("level", "INFO")
    msg = record.get("msg", "")
    event = record.get("event", msg)

    header = f"{DIM}{ts}{RESET} {_color(level, f'{level:<8}')} {BOLD}{event}{RESET}"

    lines = [header]
    for k, v in record.items():
        if k in _HEADER_FIELDS:
            continue
        lines.append(f"  {DIM}{k}:{RESET} {_format_value(v)}")

    return "\n".join(lines)


def main() -> None:
    for raw in sys.stdin:
        raw = raw.rstrip("\n")
        try:
            record = json.loads(raw)
        except json.JSONDecodeError:
            print(raw)
            continue
        if not isinstance(record, dict):
            print(raw)
            continue
        print(format_record(record))


if __name__ == "__main__":
    main()
