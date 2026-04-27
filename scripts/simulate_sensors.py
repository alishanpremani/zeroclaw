#!/usr/bin/env python3
"""
Configure and start simulated engine sensors on the ZeroClaw ESP32 firmware.
"""

import argparse
import json
import sys
import time

from zc_esp32_serial import (
    DEFAULT_BAUD,
    DEFAULT_PORT,
    drain_input,
    open_serial,
    parse_json_string,
    send_command,
)


DEMO_SENSORS = [
    {
        "pin": 25,
        "kind": "engine_speed",
        "drive_gpio": True,
        "threshold": 2500,
        "step": 225,
    },
    {
        "pin": 26,
        "kind": "air_pressure",
        "drive_gpio": True,
        "threshold": 140,
        "step": 4.5,
    },
    {
        "pin": 27,
        "kind": "fuel_temperature",
        "drive_gpio": True,
        "threshold": 75,
        "step": 2.0,
    },
]


def sensor_from_args(raw: str) -> dict:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as e:
        raise argparse.ArgumentTypeError(f"invalid sensor JSON: {e}") from e

    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("sensor JSON must be an object")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="Start simulated ESP32 sensor data.")
    parser.add_argument("--port", default=DEFAULT_PORT)
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    parser.add_argument("--timeout", type=float, default=1.0)
    parser.add_argument(
        "--interval-ms",
        type=int,
        default=500,
        help="Device-side autorun interval between simulation ticks",
    )
    parser.add_argument(
        "--clear",
        action="store_true",
        help="Clear existing simulated sensors before attaching new ones",
    )
    parser.add_argument(
        "--sensor",
        action="append",
        type=sensor_from_args,
        help='Attach a custom sensor JSON object. Example: --sensor \'{"pin":32,"kind":"oil_pressure","drive_gpio":true}\'',
    )
    parser.add_argument(
        "--no-demo",
        action="store_true",
        help="Do not attach demo sensors. Use with --sensor for custom-only setup.",
    )
    parser.add_argument("--json", action="store_true", help="Print final raw JSON state")
    args = parser.parse_args()

    sensors = []
    if not args.no_demo:
        sensors.extend(DEMO_SENSORS)
    if args.sensor:
        sensors.extend(args.sensor)

    if not sensors and not args.clear:
        print("No sensors requested. Use --sensor or omit --no-demo.", file=sys.stderr)
        return 2

    ser = open_serial(args.port, args.baud, args.timeout)
    try:
        time.sleep(0.2)
        drain_input(ser, 0.5)

        if args.clear:
            resp = send_command(ser, "sensor_sim_clear", req_id="clear", timeout=args.timeout)
            if not resp.get("ok", False):
                raise RuntimeError(resp.get("error", resp))

        for index, sensor in enumerate(sensors, start=1):
            resp = send_command(
                ser,
                "sensor_sim_attach",
                sensor,
                req_id=f"attach-{index}",
                timeout=args.timeout,
            )
            if not resp.get("ok", False):
                raise RuntimeError(resp.get("error", resp))
            print(f"attached GPIO{sensor.get('pin')}: {sensor.get('kind', 'engine_speed')}")

        resp = send_command(
            ser,
            "sensor_sim_start",
            {"interval_ms": args.interval_ms},
            req_id="start",
            timeout=args.timeout,
        )
        if not resp.get("ok", False):
            raise RuntimeError(resp.get("error", resp))

        state = parse_json_string(resp.get("result"))
        if not state:
            state = resp.get("debug", {}).get("sensor_sim", {})
        if args.json:
            print(json.dumps(state, indent=2))
        else:
            count = len(state.get("sensors", []))
            interval = state.get("autorun", {}).get("tick_interval_ms", args.interval_ms)
            print(f"started {count} simulated sensor(s), device autorun interval={interval}ms")

    finally:
        ser.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
