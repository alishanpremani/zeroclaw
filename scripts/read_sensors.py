#!/usr/bin/env python3
"""
Read and visualize simulated sensor data from the ZeroClaw ESP32 firmware.
"""

import argparse
import json
import os
import sys
import time
from typing import Any

from zc_esp32_serial import (
    DEFAULT_BAUD,
    DEFAULT_PORT,
    drain_input,
    open_serial,
    parse_json_string,
    send_command,
)


class Colors:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def wrap(self, text: str, code: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def header(self, text: str) -> str:
        return self.wrap(text, "36;1")

    def high(self, text: str) -> str:
        return self.wrap(text, "32;1")

    def low(self, text: str) -> str:
        return self.wrap(text, "2")

    def warn(self, text: str) -> str:
        return self.wrap(text, "33;1")


def load_sensor_state(ser, timeout: float) -> dict[str, Any]:
    resp = send_command(ser, "sensor_sim_list", req_id="sensors", timeout=timeout)
    if not resp.get("ok", False):
        raise RuntimeError(resp.get("error", resp))

    state = parse_json_string(resp.get("result"))
    if not state:
        state = resp.get("debug", {}).get("sensor_sim", {})
    return state if isinstance(state, dict) else {}


def level_text(level: Any, colors: Colors) -> str:
    if level == 1:
        return colors.high("HIGH")
    if level == 0:
        return colors.low("LOW")
    return "-"


def render(state: dict[str, Any], colors: Colors) -> str:
    sensors = state.get("sensors", [])
    autorun = state.get("autorun", {})
    lines = [
        colors.header(f"ZeroClaw ESP32 simulated sensors @ {time.strftime('%Y-%m-%d %H:%M:%S')}"),
        f"ticks={state.get('ticks', 0)} autorun={autorun.get('enabled', False)} interval_ms={autorun.get('tick_interval_ms', '-')}",
        "",
        f"{'GPIO':>4}  {'Sensor':<20} {'Value':>10} {'Unit':<6} {'ADC':>5} {'Volts':>7} {'Norm':>6} {'Digital'}",
        f"{'-' * 4}  {'-' * 20} {'-' * 10} {'-' * 6} {'-' * 5} {'-' * 7} {'-' * 6} {'-' * 7}",
    ]

    if not sensors:
        lines.append(colors.warn("No simulated sensors are attached. Run scripts/simulate_sensors.py first."))
        return "\n".join(lines)

    for sensor in sensors:
        if not isinstance(sensor, dict):
            continue
        adc = sensor.get("adc") if isinstance(sensor.get("adc"), dict) else {}
        value = sensor.get("value", "?")
        voltage = adc.get("voltage", "-")
        normalized = adc.get("normalized", "-")
        value_text = f"{value:.2f}" if isinstance(value, (float, int)) else str(value)
        voltage_text = f"{voltage:.3f}" if isinstance(voltage, (float, int)) else str(voltage)
        norm_text = f"{normalized:.3f}" if isinstance(normalized, (float, int)) else str(normalized)
        name = str(sensor.get("name", sensor.get("kind", "?")))[:20]
        lines.append(
            f"{sensor.get('pin', '?'):>4}  {name:<20} {value_text:>10} {str(sensor.get('unit', '')):<6} {str(adc.get('raw', '-')):>5} {voltage_text:>7} {norm_text:>6} {level_text(sensor.get('output_level'), colors)}"
        )

    return "\n".join(lines)


def clear_screen() -> None:
    sys.stdout.write("\033[2J\033[H")


def main() -> int:
    parser = argparse.ArgumentParser(description="Read simulated ESP32 sensor data.")
    parser.add_argument("--port", default=DEFAULT_PORT)
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    parser.add_argument("--timeout", type=float, default=1.0)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument("--no-clear", action="store_true")
    args = parser.parse_args()

    colors = Colors(enabled=(not args.no_color and sys.stdout.isatty()))
    ser = open_serial(args.port, args.baud, args.timeout)

    try:
        time.sleep(0.2)
        drain_input(ser, 0.5)

        while True:
            state = load_sensor_state(ser, args.timeout)
            if args.json:
                print(json.dumps(state, indent=2))
            else:
                if args.watch and not args.no_clear and os.name != "nt":
                    clear_screen()
                print(render(state, colors))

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
