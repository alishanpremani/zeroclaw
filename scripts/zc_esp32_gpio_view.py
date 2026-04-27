#!/usr/bin/env python3
"""
Visualize ZeroClaw ESP32 GPIO status over the serial JSON protocol.

Examples:
  python3 scripts/zc_esp32_gpio_view.py --port /dev/ttyUSB0
  python3 scripts/zc_esp32_gpio_view.py --port /dev/ttyUSB0 --watch
  python3 scripts/zc_esp32_gpio_view.py --port COM5 --include-protected
"""

import argparse
import json
import os
import sys
import time
from typing import Any, Optional

try:
    import serial
except ImportError:
    print("Missing dependency: pyserial. Install with: pip3 install pyserial", file=sys.stderr)
    raise SystemExit(1)


DEFAULT_PORT = "/dev/ttyUSB0"
DEFAULT_BAUD = 115200


class Colors:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def wrap(self, text: str, code: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def high(self, text: str) -> str:
        return self.wrap(text, "32;1")

    def low(self, text: str) -> str:
        return self.wrap(text, "2")

    def warn(self, text: str) -> str:
        return self.wrap(text, "33;1")

    def error(self, text: str) -> str:
        return self.wrap(text, "31;1")

    def header(self, text: str) -> str:
        return self.wrap(text, "36;1")


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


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


def load_snapshot(
    ser: serial.Serial,
    timeout: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    caps_resp = send_command(ser, "capabilities", req_id="caps", timeout=timeout)
    if not caps_resp.get("ok", False):
        raise RuntimeError(f"capabilities failed: {caps_resp.get('error', caps_resp)}")

    state_resp = send_command(ser, "debug_state", req_id="state", timeout=timeout)
    if not state_resp.get("ok", False):
        raise RuntimeError(f"debug_state failed: {state_resp.get('error', state_resp)}")

    caps = parse_json_string(caps_resp.get("result"))
    state = state_resp.get("debug")
    if not isinstance(state, dict):
        state = parse_json_string(state_resp.get("result"))

    return caps, state


def level_text(level: Any, colors: Colors) -> str:
    if level == 1:
        return colors.high("HIGH")
    if level == 0:
        return colors.low("LOW")
    return "?"


def access_for_pin(pin: int, caps: dict[str, Any]) -> str:
    readable = set(caps.get("gpio_read", []))
    writable = set(caps.get("gpio_write", []))
    if pin in writable:
        return "R/W"
    if pin in readable:
        return "R"
    return "-"


def collect_protected(caps: dict[str, Any]) -> dict[int, str]:
    protected: dict[int, str] = {}
    raw = caps.get("protected", {})
    if not isinstance(raw, dict):
        return protected

    for reason, pins in raw.items():
        if not isinstance(pins, list):
            continue
        for pin in pins:
            if isinstance(pin, int):
                protected[pin] = str(reason)

    return protected


def render_snapshot(
    caps: dict[str, Any],
    state: dict[str, Any],
    colors: Colors,
    include_protected: bool,
) -> str:
    gpio_state = state.get("gpio") if isinstance(state.get("gpio"), dict) else state
    sensor_state = state.get("sensor_sim") if isinstance(state.get("sensor_sim"), dict) else {}

    pin_rows = {}
    for row in gpio_state.get("pins", []):
        if isinstance(row, dict) and isinstance(row.get("pin"), int):
            pin_rows[row["pin"]] = row

    protected = collect_protected(caps)
    all_pins = set(caps.get("gpio", [])) | set(pin_rows)
    if include_protected:
        all_pins |= set(protected)

    lines = []
    title = f"ZeroClaw ESP32 GPIO status @ {now()}"
    lines.append(colors.header(title))
    lines.append("")
    lines.append(
        f"{'GPIO':>4}  {'Access':<6} {'Mode':<10} {'Level':<6} {'Last':<6} {'Notes'}"
    )
    lines.append(f"{'-' * 4}  {'-' * 6} {'-' * 10} {'-' * 6} {'-' * 6} {'-' * 24}")

    input_only = set(caps.get("input_only", []))

    for pin in sorted(p for p in all_pins if isinstance(p, int)):
        if pin in protected and not include_protected:
            continue

        row = pin_rows.get(pin, {})
        notes = []

        if pin in protected:
            access = "LOCK"
            mode = "PROTECTED"
            level = "?"
            last = "-"
            notes.append(protected[pin])
        else:
            access = access_for_pin(pin, caps)
            output_enabled = bool(row.get("output_enabled", False))
            mode = "OUTPUT" if output_enabled else "INPUT"
            if pin in input_only:
                mode = "INPUT_ONLY"
                notes.append("input-only")
            level = level_text(row.get("level"), colors)
            last_value = row.get("last_written")
            last = "-" if last_value is None else level_text(last_value, colors)

        if access == "-":
            notes.append("not advertised")

        note_text = ", ".join(notes)
        lines.append(f"{pin:>4}  {access:<6} {mode:<10} {level:<6} {last:<6} {note_text}")

    sensors = sensor_state.get("sensors", [])
    if sensors:
        lines.append("")
        lines.append(colors.header("Simulated sensors"))
        lines.append(
            f"{'GPIO':>4}  {'Sensor':<20} {'Value':>10} {'Unit':<6} {'ADC':>5} {'Volts':>7} {'Drive':<6} {'Threshold':>10} {'Out'}"
        )
        lines.append(
            f"{'-' * 4}  {'-' * 20} {'-' * 10} {'-' * 6} {'-' * 5} {'-' * 7} {'-' * 6} {'-' * 10} {'-' * 4}"
        )
        for sensor in sensors:
            if not isinstance(sensor, dict):
                continue
            pin = sensor.get("pin", "?")
            name = str(sensor.get("name", sensor.get("kind", "?")))[:20]
            value = sensor.get("value", "?")
            unit = str(sensor.get("unit", ""))[:6]
            drive = "yes" if sensor.get("drive_gpio") else "no"
            threshold = sensor.get("threshold", "-")
            out = sensor.get("output_level")
            adc = sensor.get("adc") if isinstance(sensor.get("adc"), dict) else {}
            adc_raw = adc.get("raw", "-")
            adc_voltage = adc.get("voltage", "-")

            value_text = f"{value:.2f}" if isinstance(value, (float, int)) else str(value)
            threshold_text = (
                f"{threshold:.2f}" if isinstance(threshold, (float, int)) else str(threshold)
            )
            adc_text = str(adc_raw)
            voltage_text = (
                f"{adc_voltage:.3f}" if isinstance(adc_voltage, (float, int)) else str(adc_voltage)
            )
            out_text = "-" if out is None else level_text(out, colors)
            lines.append(
                f"{pin:>4}  {name:<20} {value_text:>10} {unit:<6} {adc_text:>5} {voltage_text:>7} {drive:<6} {threshold_text:>10} {out_text}"
            )

    ignored = state.get("_ignored_serial_lines")
    if ignored:
        lines.append("")
        lines.append(colors.warn(f"Ignored serial noise: {ignored!r}"))

    lines.append("")
    lines.append("Protected pins are hidden by default. Use --include-protected to show them.")
    lines.append("Press Ctrl-C to exit watch mode.")
    return "\n".join(lines)


def clear_screen() -> None:
    sys.stdout.write("\033[2J\033[H")


def main() -> int:
    parser = argparse.ArgumentParser(description="Visualize ZeroClaw ESP32 GPIO status.")
    parser.add_argument("--port", default=DEFAULT_PORT, help="Serial port path")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD, help="Serial baud rate")
    parser.add_argument("--timeout", type=float, default=1.0, help="Serial response timeout")
    parser.add_argument("--watch", action="store_true", help="Refresh continuously")
    parser.add_argument("--interval", type=float, default=1.0, help="Watch refresh interval")
    parser.add_argument(
        "--include-protected",
        action="store_true",
        help="Show UART0 and flash pins that firmware refuses to control",
    )
    parser.add_argument("--json", action="store_true", help="Print raw snapshot JSON")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI colors")
    parser.add_argument("--no-clear", action="store_true", help="Do not clear screen in watch mode")
    args = parser.parse_args()

    colors = Colors(enabled=(not args.no_color and sys.stdout.isatty()))

    try:
        ser = open_serial(args.port, args.baud, timeout=args.timeout)
    except Exception as e:
        print(f"Failed to open {args.port}: {e}", file=sys.stderr)
        return 1

    try:
        time.sleep(0.2)
        drain_input(ser, duration=0.5)

        while True:
            try:
                caps, state = load_snapshot(
                    ser,
                    timeout=args.timeout,
                )
            except Exception as e:
                print(colors.error(f"Snapshot failed: {e}"), file=sys.stderr)
                return 1

            if args.json:
                print(json.dumps({"capabilities": caps, "debug_state": state}, indent=2))
            else:
                if args.watch and not args.no_clear and os.name != "nt":
                    clear_screen()
                print(render_snapshot(caps, state, colors, args.include_protected))

            if not args.watch:
                break

            time.sleep(max(args.interval, 0.1))

    except KeyboardInterrupt:
        return 0
    finally:
        ser.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
