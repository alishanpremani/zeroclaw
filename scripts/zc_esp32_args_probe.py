#!/usr/bin/env python3
import argparse
import json
import time
import serial
import sys


def drain_input(ser, duration=0.1):
    end = time.time() + duration
    drained = b""

    while time.time() < end:
        waiting = ser.in_waiting
        if waiting:
            drained += ser.read(waiting)
        else:
            time.sleep(0.01)

    if drained:
        print(f"[DRAINED] {drained.decode('utf-8', errors='replace')!r}")


def send_cmd(ser, cmd, args=None, req_id="1", wait=1.0):
    if args is None:
        args = {}

    msg = {
        "id": str(req_id),
        "cmd": cmd,
        "args": args,
    }

    line = json.dumps(msg, separators=(",", ":")) + "\n"
    drain_input(ser)
    print(f"[TX] {line.strip()}")
    ser.write(line.encode())
    ser.flush()

    end = time.time() + wait
    got_any = False

    while time.time() < end:
        data = ser.readline()
        if not data:
            continue

        got_any = True
        raw = data.decode("utf-8", errors="replace").strip()
        print(f"[RX RAW] {raw!r}")

        try:
            obj = json.loads(raw)
            print("[RX JSON]")
            print(json.dumps(obj, indent=2))

            if str(obj.get("id", "")) == str(req_id):
                return obj
        except json.JSONDecodeError:
            pass

    if not got_any:
        print("[RX] no response")
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=115200)
    args = ap.parse_args()

    ser = serial.Serial(args.port, args.baud, timeout=0.2, write_timeout=1.0)

    try:
        print(f"[+] Opened {args.port} @ {args.baud}")
        print("[+] Waiting for boot logs...")
        time.sleep(2.0)

        drain_input(ser, duration=0.5)

        print()
        print("[+] Testing ESP32 ZeroClaw protocol using id/cmd/args...")
        print()

        req = 1
        send_cmd(ser, "debug_state", req_id=req)
        req += 1
        time.sleep(0.25)

        # Firmware README says default GPIO 2 and 13 are configured for output.
        for pin in [2, 13]:
            send_cmd(ser, "gpio_write", {"pin": pin, "value": 1}, req_id=req)
            req += 1
            time.sleep(0.25)

            send_cmd(ser, "gpio_read", {"pin": pin}, req_id=req)
            req += 1
            time.sleep(0.25)

            send_cmd(ser, "gpio_write", {"pin": pin, "value": 0}, req_id=req)
            req += 1
            time.sleep(0.25)

            send_cmd(ser, "gpio_read", {"pin": pin}, req_id=req)
            req += 1
            time.sleep(0.25)

        print()
        print("[+] Interactive mode. Examples:")
        print('    {"cmd":"debug_state","args":{}}')
        print('    {"cmd":"gpio_read","args":{"pin":2}}')
        print('    {"cmd":"gpio_write","args":{"pin":2,"value":1}}')
        print("    exit")
        print()

        while True:
            line = input("> ").strip()
            if line in {"exit", "quit"}:
                break
            if not line:
                continue

            try:
                obj = json.loads(line)
            except Exception as e:
                print(f"Invalid JSON: {e}")
                continue

            cmd = obj.get("cmd")
            cmd_args = obj.get("args", {})
            if not cmd:
                print("Missing cmd")
                continue

            send_cmd(ser, cmd, cmd_args, req_id=req)
            req += 1

    finally:
        ser.close()


if __name__ == "__main__":
    main()
