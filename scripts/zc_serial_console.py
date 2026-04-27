#!/usr/bin/env python3
"""
Raw ZeroClaw ESP32 serial console.

Does NOT assume gpio_read/gpio_write exist.
It sends newline-delimited JSON or raw strings to /dev/ttyUSB0 and prints
whatever the ESP32 returns.

Install:
  pip3 install pyserial

Run:
  python3 zc_serial_console.py --port /dev/ttyUSB0

Examples inside the console:
  ping
  {"cmd":"ping","params":{}}
  {"cmd":"capabilities","params":{}}
  {"cmd":"help","params":{}}
  raw:hello
  exit
"""

import argparse
import json
import sys
import time
import threading
from typing import Optional

import serial


COMMON_PROBES = [
    {"cmd": "ping", "params": {}},
    {"cmd": "hello", "params": {}},
    {"cmd": "help", "params": {}},
    {"cmd": "version", "params": {}},
    {"cmd": "info", "params": {}},
    {"cmd": "capabilities", "params": {}},
    {"cmd": "list_commands", "params": {}},
    {"cmd": "commands", "params": {}},
    {"cmd": "status", "params": {}},
]


def open_serial(port: str, baud: int, timeout: float) -> serial.Serial:
    ser = serial.Serial(
        port=port,
        baudrate=baud,
        timeout=timeout,
        write_timeout=timeout,
    )

    # Many ESP32 dev boards reset when the serial port opens.
    time.sleep(2.0)

    ser.reset_input_buffer()
    ser.reset_output_buffer()
    return ser


def reader_loop(ser: serial.Serial, stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            data = ser.readline()
            if not data:
                continue

            text = data.decode("utf-8", errors="replace").rstrip("\r\n")

            # Print both parsed JSON and raw text when possible.
            try:
                obj = json.loads(text)
                pretty = json.dumps(obj, indent=2)
                print(f"\n[RX JSON]\n{pretty}\n> ", end="", flush=True)
            except json.JSONDecodeError:
                print(f"\n[RX RAW] {text!r}\n> ", end="", flush=True)

        except serial.SerialException as e:
            print(f"\n[!] Serial error in reader: {e}", file=sys.stderr)
            stop_event.set()
            break
        except Exception as e:
            print(f"\n[!] Reader error: {e}", file=sys.stderr)


def send_line(ser: serial.Serial, line: str) -> None:
    if not line.endswith("\n"):
        line += "\n"

    ser.write(line.encode("utf-8"))
    ser.flush()


def to_zeroclaw_json(user_input: str) -> str:
    """
    Convenience behavior:
      ping
    becomes:
      {"cmd":"ping","params":{}}

    JSON input is sent as-is:
      {"cmd":"ping","params":{}}

    Raw input can be forced:
      raw:hello
    sends:
      hello
    """
    s = user_input.strip()

    if s.startswith("raw:"):
        return s[len("raw:"):]

    if s.startswith("{"):
        # Validate JSON, then compact it.
        obj = json.loads(s)
        return json.dumps(obj, separators=(",", ":"))

    # Treat a bare word as a ZeroClaw-style command.
    return json.dumps({"cmd": s, "params": {}}, separators=(",", ":"))


def run_probe_mode(ser: serial.Serial, delay: float) -> None:
    print("[+] Sending common non-GPIO probe commands...")
    for probe in COMMON_PROBES:
        line = json.dumps(probe, separators=(",", ":"))
        print(f"[TX] {line}")
        send_line(ser, line)
        time.sleep(delay)


def interactive_console(ser: serial.Serial) -> None:
    stop_event = threading.Event()
    reader = threading.Thread(target=reader_loop, args=(ser, stop_event), daemon=True)
    reader.start()

    print("[+] Interactive console ready.")
    print("[+] Type a bare command like: ping")
    print('[+] Or full JSON like: {"cmd":"capabilities","params":{}}')
    print("[+] Or raw text like: raw:hello")
    print("[+] Type exit or quit to leave.")
    print()

    try:
        while not stop_event.is_set():
            try:
                user_input = input("> ")
            except EOFError:
                break

            stripped = user_input.strip()
            if not stripped:
                continue

            if stripped.lower() in {"exit", "quit"}:
                break

            try:
                outbound = to_zeroclaw_json(stripped)
            except Exception as e:
                print(f"[!] Could not parse input: {e}")
                continue

            print(f"[TX] {outbound!r}")
            try:
                send_line(ser, outbound)
            except Exception as e:
                print(f"[!] Send failed: {e}")
                break

    finally:
        stop_event.set()
        time.sleep(0.1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Raw serial console for ZeroClaw ESP32 firmware.")
    parser.add_argument("--port", default="/dev/ttyUSB0", help="Serial device path")
    parser.add_argument("--baud", type=int, default=115200, help="Baud rate")
    parser.add_argument("--timeout", type=float, default=0.2, help="Serial read timeout")
    parser.add_argument(
        "--probe",
        action="store_true",
        help="Send common non-GPIO discovery commands before opening the console",
    )
    parser.add_argument(
        "--probe-only",
        action="store_true",
        help="Send common non-GPIO discovery commands and exit",
    )
    parser.add_argument(
        "--probe-delay",
        type=float,
        default=0.35,
        help="Delay between probe commands",
    )

    args = parser.parse_args()

    try:
        ser = open_serial(args.port, args.baud, args.timeout)
    except Exception as e:
        print(f"[!] Failed to open {args.port}: {e}", file=sys.stderr)
        print()
        print("Try:")
        print(f"  sudo chmod a+rw {args.port}")
        print("or:")
        print('  sudo usermod -aG dialout "$USER"')
        print("  newgrp dialout")
        return 1

    print(f"[+] Opened {args.port} at {args.baud} baud")

    try:
        if args.probe or args.probe_only:
            run_probe_mode(ser, args.probe_delay)
            time.sleep(1.0)

        if args.probe_only:
            print("[+] Done.")
            return 0

        interactive_console(ser)

    finally:
        ser.close()
        print("[+] Closed serial port")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
