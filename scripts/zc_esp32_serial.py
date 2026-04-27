#!/usr/bin/env python3
import json
import time
from typing import Any, Optional

import serial


DEFAULT_PORT = "/dev/ttyUSB0"
DEFAULT_BAUD = 115200


def open_serial(port: str, baud: int, timeout: float) -> serial.Serial:
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baud
    ser.timeout = timeout
    ser.write_timeout = 1.0
    ser.dtr = False
    ser.rts = False
    ser.open()
    ser.setDTR(False)
    ser.setRTS(False)
    return ser


def drain_input(ser: serial.Serial, duration: float = 0.1) -> bytes:
    end = time.time() + duration
    chunks = []

    while time.time() < end:
        waiting = ser.in_waiting
        if waiting:
            chunks.append(ser.read(waiting))
        else:
            time.sleep(0.01)

    return b"".join(chunks)


def send_command(
    ser: serial.Serial,
    cmd: str,
    args: Optional[dict[str, Any]] = None,
    req_id: str = "1",
    timeout: float = 1.0,
) -> dict[str, Any]:
    if args is None:
        args = {}

    drain_input(ser)
    payload = json.dumps(
        {"id": req_id, "cmd": cmd, "args": args},
        separators=(",", ":"),
    ).encode("utf-8") + b"\n"
    ser.write(payload)
    ser.flush()

    deadline = time.time() + timeout
    ignored = []

    while time.time() < deadline:
        raw = ser.readline()
        if not raw:
            continue

        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            continue

        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            ignored.append(text)
            continue

        if str(obj.get("id", "")) == str(req_id):
            if ignored:
                obj["_ignored_serial_lines"] = ignored
            return obj

        ignored.append(text)

    detail = f"; ignored={ignored!r}" if ignored else ""
    raise TimeoutError(f"timeout waiting for response to {cmd}{detail}")


def parse_json_string(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}
