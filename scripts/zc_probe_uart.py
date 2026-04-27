#!/usr/bin/env python3
import argparse
import json
import time
import serial
import sys


PROBES = [
    # Firmware/SerialPeripheral JSON shape
    {"id": "probe-ping", "cmd": "ping", "args": {}},
    {"id": "probe-capabilities", "cmd": "capabilities", "args": {}},
    {"id": "probe-debug-state", "cmd": "debug_state", "args": {}},
    {"id": "probe-gpio2-read", "cmd": "gpio_read", "args": {"pin": 2}},

    # Alternate protocol shape used by newer hardware transport helpers
    {"cmd": "ping", "params": {}},
    {"cmd": "capabilities", "params": {}},
    {"cmd": "help", "params": {}},
    {"cmd": "version", "params": {}},
    {"cmd": "info", "params": {}},
    {"cmd": "status", "params": {}},
    {"cmd": "commands", "params": {}},
    {"cmd": "list_commands", "params": {}},

    # Possible alternate firmware naming
    {"cmd": "get_capabilities", "params": {}},
    {"cmd": "get_info", "params": {}},
    {"cmd": "hello", "params": {}},

    # Same commands with missing params, in case firmware expects looser JSON
    {"cmd": "ping"},
    {"cmd": "help"},
    {"cmd": "version"},
]


RAW_PROBES = [
    "ping",
    "help",
    "version",
    "info",
    "status",
    "capabilities",
    "?",
]


def now():
    return time.strftime("%H:%M:%S")


def open_port(path, baud):
    ser = serial.Serial()
    ser.port = path
    ser.baudrate = baud
    ser.timeout = 0.05
    ser.write_timeout = 1.0

    # Do not aggressively toggle control lines.
    # ESP32 boards often reset when DTR/RTS change.
    ser.dtr = False
    ser.rts = False

    ser.open()

    # Try to keep ESP32 out of bootloader mode.
    ser.setDTR(False)
    ser.setRTS(False)

    return ser


def read_available(ser, duration=1.0):
    end = time.time() + duration
    chunks = []

    while time.time() < end:
        data = ser.read(4096)
        if data:
            chunks.append(data)
            sys.stdout.write(f"[{now()}] RX BYTES: {data!r}\n")
            try:
                sys.stdout.write(f"[{now()}] RX TEXT : {data.decode('utf-8', errors='replace')}\n")
            except Exception:
                pass
            sys.stdout.flush()
        else:
            time.sleep(0.02)

    return b"".join(chunks)


def send_and_read(ser, payload: bytes, wait=0.75):
    print(f"[{now()}] TX BYTES: {payload!r}")
    ser.write(payload)
    ser.flush()
    return read_available(ser, wait)


def wait_for_ready(ser, timeout=5.0):
    print(f"[{now()}] Waiting for boot/ready logs...")
    end = time.time() + timeout
    seen = b""

    while time.time() < end:
        data = ser.read(4096)
        if data:
            seen += data
            print(f"[{now()}] RX BYTES: {data!r}")
            text = data.decode("utf-8", errors="replace")
            print(f"[{now()}] RX TEXT : {text}", end="" if text.endswith("\n") else "\n")

            lower = seen.lower()
            if b"ready" in lower or b"zeroclaw" in lower:
                print(f"[{now()}] Saw ZeroClaw/ready log.")
                return True
        else:
            time.sleep(0.02)

    print(f"[{now()}] Did not see ready log within timeout. Continuing anyway.")
    return False


def interactive(ser):
    print()
    print("Interactive mode.")
    print("Type JSON or raw text. Examples:")
    print('  {"id":"1","cmd":"ping","args":{}}')
    print("  raw:ping")
    print("  exit")
    print()

    while True:
        line = input("> ").strip()
        if not line:
            continue

        if line in {"exit", "quit"}:
            return

        if line.startswith("raw:"):
            payload = line[4:].encode() + b"\n"
        else:
            # If user gave JSON, compact/validate it.
            # If user gave a bare word, convert to ZeroClaw JSON command.
            if line.startswith("{"):
                obj = json.loads(line)
            else:
                obj = {"id": "interactive", "cmd": line, "args": {}}
            payload = json.dumps(obj, separators=(",", ":")).encode() + b"\n"

        send_and_read(ser, payload, wait=1.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--no-ready-wait", action="store_true")
    ap.add_argument("--interactive", action="store_true")
    args = ap.parse_args()

    print(f"[{now()}] Opening {args.port} @ {args.baud}")
    ser = open_port(args.port, args.baud)

    try:
        # Clear old junk, but keep a tiny delay so boot logs after open are captured.
        time.sleep(0.2)
        read_available(ser, duration=0.5)

        if not args.no_ready_wait:
            wait_for_ready(ser, timeout=5.0)

        print()
        print(f"[{now()}] Sending JSON probes with LF...")
        for obj in PROBES:
            payload = json.dumps(obj, separators=(",", ":")).encode() + b"\n"
            send_and_read(ser, payload, wait=0.5)
            time.sleep(0.1)

        print()
        print(f"[{now()}] Sending JSON probes with CRLF...")
        for obj in PROBES[:5]:
            payload = json.dumps(obj, separators=(",", ":")).encode() + b"\r\n"
            send_and_read(ser, payload, wait=0.5)
            time.sleep(0.1)

        print()
        print(f"[{now()}] Sending raw text probes...")
        for cmd in RAW_PROBES:
            send_and_read(ser, cmd.encode() + b"\n", wait=0.5)
            time.sleep(0.1)

        if args.interactive:
            interactive(ser)

    finally:
        ser.close()
        print(f"[{now()}] Closed {args.port}")


if __name__ == "__main__":
    main()
