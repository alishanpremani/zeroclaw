---
name: device-health-status
description: "Use this skill when the user wants to query or operate the local device_health_status tool for ESP32 telemetry. It runs ~/.zeroclaw/tools/device_health_status/device_health_status.py with JSON input and returns parsed output."
---

# Device Health Status Skill

Use this skill when the user asks to run sensor actions against the local `device_health_status` tool.

## What this skill does

- Calls the tool executable at `~/.zeroclaw/tools/device_health_status/device_health_status.py`.
- Sends one JSON argument payload (the tool's expected interface).
- Parses the tool response and prints either:
  - the inner telemetry payload (`output`) when success is true
  - the top-level error when success is false

## Command

Use:

```bash
python3 .claude/skills/device-health-status/scripts/call_device_health_status.py --device-id esp32-a --action sensor_read --mode sim --seed 7
```

## Common actions

- `sensor_list_options`
- `sensor_enable --sensor <name>`
- `sensor_disable --sensor <name>`
- `sensor_read`

## Notes

- Default `mode` is `sim`.
- `serial` mode depends on the tool implementation and hardware readiness.
- Override config with `--config-path <path>` if needed.
