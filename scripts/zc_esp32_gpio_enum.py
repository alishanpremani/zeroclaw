#!/usr/bin/env python3
"""
Enumerate GPIO pins exposed by ZeroClaw ESP32 firmware.

This talks directly to the ZeroClaw serial JSON protocol:
  Host -> Device: {"cmd":"gpio_read","params":{"pin":25}}\n
  Host -> Device: {"cmd":"gpio_write","params":{"pin":25,"value":1}}\n

Usage:
  python zc_esp32_gpio_enum.py --port COM5
  python zc_esp32_gpio_enum.py --port /dev/ttyUSB0
  python zc_esp32_gpio_enum.py --port /dev/cu.usbserial-0001

Install:
  pip install pyserial
"""

import argparse
import json
import sys
import time
from dataclasses import dataclass
from typing import Any, Optional

import serial


# ESP32 classic GPIO notes:
# - GPIO 0, 2, 4, 5, 12, 15 can affect boot strapping depending on board.
# - GPIO 6-11 are usually connected to SPI flash. Do not touch.
# - GPIO 34-39 are input-only.
# - GPIO 1/3 are usually UART0 TX/RX, used by USB serial on many boards.
DEFAULT_SAFE_PINS = [
    0, 1, 2, 3, 4, 5,
    12, 13, 14, 15,
    16, 17, 18, 19,
    21, 22, 23,
    25, 26, 27,
    32, 33,
    34, 35, 36, 39,
]

DANGEROUS_FLASH_PINS = {6, 7, 8, 9, 10, 11}
INPUT_ONLY_PINS = {34, 35, 36, 37, 38, 39}


@dataclass
class ProbeResult:
    pin: int
    ping_ok: bool = False
    read_ok: bool = False
    write_low_ok: bool = False
    write_high_ok: bool = False
    final_read_ok: bool = False
    final_value: Optional[Any] = None
    error: Optional[str] = None


class ZeroClawSerial:
    def __init__(self, port: str, baud: int = 115200, timeout: float = 1.0):
        self.ser = serial.Serial(
            port=port,
            baudrate=baud,
            timeout=timeout,
            write_timeout=timeout,
        )

        # Let ESP32 reset/settle after serial open.
        time.sleep(2.0)
        self.flush()

    def close(self) -> None:
        self.ser.close()

    def flush(self) -> None:
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()

    def command(self, cmd: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if params is None:
            params = {}

        msg = {
            "cmd": cmd,
            "params": params,
        }

        wire = json.dumps(msg, separators=(",", ":")) + "\n"
        self.ser.write(wire.encode("utf-8"))
        self.ser.flush()

        line = self.ser.readline()
        if not line:
            raise TimeoutError(f"timeout waiting for response to {cmd}")

        raw = line.decode("utf-8", errors="replace").strip()

        try:
            resp = json.loads(raw)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"non-json response to {cmd}: {raw!r}") from e

        if not isinstance(resp, dict):
            raise RuntimeError(f"invalid response object to {cmd}: {resp!r}")

        return resp

    def ok_command(self, cmd: str, params: Optional[dict[str, Any]] = None) -> tuple[bool, dict[str, Any]]:
        try:
            resp = self.command(cmd, params)
            return bool(resp.get("ok", False)), resp
        except Exception as e:
            return False, {"ok": False, "error": str(e)}


def extract_value(resp: dict[str, Any]) -> Optional[Any]:
    data = resp.get("data")
    if isinstance(data, dict):
        for key in ("value", "level", "state"):
            if key in data:
                return data[key]
    return data


def probe_pin(zc: ZeroClawSerial, pin: int, do_write: bool) -> ProbeResult:
    result = ProbeResult(pin=pin)

    # Read first. This is the least destructive operation.
    ok, resp = zc.ok_command("gpio_read", {"pin": pin})
    result.read_ok = ok

    if not ok:
        result.error = str(resp.get("error", resp))
        return result

    if do_write and pin not in INPUT_ONLY_PINS:
        ok_low, resp_low = zc.ok_command("gpio_write", {"pin": pin, "value": 0})
        result.write_low_ok = ok_low

        time.sleep(0.03)

        ok_high, resp_high = zc.ok_command("gpio_write", {"pin": pin, "value": 1})
        result.write_high_ok = ok_high

        if not ok_low:
            result.error = f"write low failed: {resp_low.get('error', resp_low)}"
        elif not ok_high:
            result.error = f"write high failed: {resp_high.get('error', resp_high)}"

        time.sleep(0.03)

    ok, resp = zc.ok_command("gpio_read", {"pin": pin})
    result.final_read_ok = ok
    result.final_value = extract_value(resp) if ok else None

    if not ok and result.error is None:
        result.error = str(resp.get("error", resp))

    return result


def print_result(r: ProbeResult) -> None:
    capabilities = []

    if r.read_ok:
        capabilities.append("read")

    if r.pin in INPUT_ONLY_PINS:
        capabilities.append("input-only")
    else:
        if r.write_low_ok or r.write_high_ok:
            capabilities.append("write")
        elif r.read_ok:
            capabilities.append("read-only-or-write-failed")

    status = "OK" if r.read_ok else "FAIL"
    caps = ", ".join(capabilities) if capabilities else "-"
    value = "" if r.final_value is None else f" final={r.final_value!r}"
    error = "" if not r.error else f" error={r.error}"

    print(f"GPIO {r.pin:>2}: {status:<4} {caps}{value}{error}")


def parse_pin_list(s: str) -> list[int]:
    pins: list[int] = []

    for part in s.split(","):
        part = part.strip()
        if not part:
            continue

        if "-" in part:
            start_s, end_s = part.split("-", 1)
            start = int(start_s, 0)
            end = int(end_s, 0)
            pins.extend(range(start, end + 1))
        else:
            pins.append(int(part, 0))

    return sorted(set(pins))


def main() -> int:
    parser = argparse.ArgumentParser(description="Enumerate ZeroClaw ESP32 GPIO pins over serial JSON.")
    parser.add_argument("--port", required=True, help="Serial port, e.g. COM5, /dev/ttyUSB0, /dev/cu.usbserial-0001")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument(
        "--pins",
        default=",".join(str(p) for p in DEFAULT_SAFE_PINS),
        help="Pins to probe. Supports ranges. Example: 0-5,12-19,21-23,25-27,32-39",
    )
    parser.add_argument(
        "--include-flash-pins",
        action="store_true",
        help="Also probe GPIO 6-11. Usually unsafe on ESP32 because they are connected to SPI flash.",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Only issue gpio_read. Do not issue gpio_write.",
    )
    parser.add_argument(
        "--try-capabilities",
        action="store_true",
        help="Try ZeroClaw capabilities command before probing.",
    )

    args = parser.parse_args()

    pins = parse_pin_list(args.pins)

    if not args.include_flash_pins:
        pins = [p for p in pins if p not in DANGEROUS_FLASH_PINS]

    try:
        zc = ZeroClawSerial(args.port, args.baud)
    except Exception as e:
        print(f"Failed to open serial port {args.port}: {e}", file=sys.stderr)
        return 1

    try:
        print(f"[+] Connected to {args.port} at {args.baud}")
        print("[+] Probing ZeroClaw firmware...")

        ok, resp = zc.ok_command("ping")
        if ok:
            print(f"[+] ping OK: {resp.get('data', {})}")
        else:
            print(f"[!] ping failed: {resp.get('error', resp)}")
            print("[!] Continuing anyway; some firmware builds may not implement ping.")

        if args.try_capabilities:
            ok, resp = zc.ok_command("capabilities")
            if ok:
                print(f"[+] capabilities: {json.dumps(resp.get('data', {}), indent=2)}")
            else:
                print(f"[!] capabilities failed: {resp.get('error', resp)}")

        print()
        print("[+] GPIO probe results:")
        print()

        good = []
        bad = []

        for pin in pins:
            r = probe_pin(zc, pin, do_write=not args.no_write)
            print_result(r)

            if r.read_ok:
                good.append(pin)
            else:
                bad.append(pin)

        print()
        print("[+] Summary")
        print(f"Readable pins: {good}")
        print(f"Failed pins:   {bad}")

        print()
        print("[+] Suggested ZeroClaw ESP32 GPIO allowlist:")
        print(json.dumps({"esp32_gpio_pins": good}, indent=2))

    finally:
        zc.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
