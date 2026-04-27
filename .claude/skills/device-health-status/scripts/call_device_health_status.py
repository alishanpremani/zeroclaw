#!/usr/bin/env python3
"""Small wrapper to call local device_health_status tool."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


DEFAULT_TOOL_PATH = Path.home() / ".zeroclaw" / "tools" / "device_health_status" / "device_health_status.py"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Call device_health_status.py with JSON payload")
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--action", default="sensor_read")
    parser.add_argument("--mode", default="sim", choices=["sim", "serial"])
    parser.add_argument("--seed", type=int)
    parser.add_argument("--sensor")
    parser.add_argument("--config-path")
    parser.add_argument("--tool-path", default=str(DEFAULT_TOOL_PATH))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    tool_path = Path(args.tool_path).expanduser()
    if not tool_path.exists():
        print(f"tool not found: {tool_path}", file=sys.stderr)
        return 1

    payload = {
        "device_id": args.device_id,
        "action": args.action,
        "mode": args.mode,
    }
    if args.seed is not None:
        payload["seed"] = args.seed
    if args.sensor:
        payload["sensor"] = args.sensor
    if args.config_path:
        payload["config_path"] = args.config_path

    proc = subprocess.run(
        [str(tool_path), json.dumps(payload)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        print(proc.stderr.strip() or proc.stdout.strip() or "tool execution failed", file=sys.stderr)
        return proc.returncode

    raw = proc.stdout.strip()
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        print(raw)
        return 0

    if envelope.get("success"):
        output = envelope.get("output")
        if isinstance(output, str):
            try:
                print(json.dumps(json.loads(output), indent=2, sort_keys=True))
            except json.JSONDecodeError:
                print(output)
        else:
            print(json.dumps(output, indent=2, sort_keys=True))
        return 0

    error = envelope.get("error") or "unknown error"
    print(str(error), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
