//! ZeroClaw ESP32 firmware — JSON-over-serial peripheral.
//!
//! Listens for newline-delimited JSON commands on UART0, executes gpio_read/gpio_write,
//! responds with JSON. Compatible with host ZeroClaw SerialPeripheral protocol.
//!
//! Protocol: same as STM32 — see docs/hardware-peripherals-design.md

mod simulation;

use esp_idf_svc::hal::peripherals::Peripherals;
use esp_idf_svc::hal::uart::{UartConfig, UartDriver};
use esp_idf_svc::hal::units::Hertz;
use esp_idf_svc::nvs::{EspDefaultNvs, EspDefaultNvsPartition};
use esp_idf_svc::sys::{
    esp, esp_timer_get_time, gpio_get_level, gpio_mode_t_GPIO_MODE_INPUT,
    gpio_mode_t_GPIO_MODE_OUTPUT, gpio_num_t, gpio_set_direction, gpio_set_level,
};
use log::{info, warn};
use serde::{Deserialize, Serialize};
use simulation::sensor_sim::SensorSimulator;

const MAX_GPIO: usize = 40;
const VALID_GPIOS: &[i32] = &[
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 23, 25, 26, 27,
    32, 33, 34, 35, 36, 39,
];
const UART0_GPIOS: &[i32] = &[1, 3];
const FLASH_GPIOS: &[i32] = &[6, 7, 8, 9, 10, 11];
const INPUT_ONLY_GPIOS: &[i32] = &[34, 35, 36, 39];
const NVS_NAMESPACE: &str = "zeroclaw";
const SENSOR_SIM_NVS_KEY: &str = "sensor_sim";
const SENSOR_SIM_MAX_NVS_BYTES: usize = 4000;

/// Incoming command from host.
#[derive(Debug, Deserialize)]
struct Request {
    #[serde(default = "default_id")]
    id: String,
    cmd: String,
    #[serde(default, alias = "params")]
    args: serde_json::Value,
}

/// Outgoing response to host.
#[derive(Debug, Serialize)]
struct Response {
    id: String,
    ok: bool,
    result: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    debug: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

fn default_id() -> String {
    "0".to_string()
}

#[derive(Debug)]
struct GpioState {
    output_enabled: [bool; MAX_GPIO],
    last_written: [Option<u8>; MAX_GPIO],
}

impl GpioState {
    fn new() -> Self {
        Self {
            output_enabled: [false; MAX_GPIO],
            last_written: [None; MAX_GPIO],
        }
    }
}

fn main() -> anyhow::Result<()> {
    esp_idf_svc::sys::link_patches();
    esp_idf_svc::log::EspLogger::initialize_default();

    let peripherals = Peripherals::take()?;
    let pins = peripherals.pins;
    let mut gpio_state = GpioState::new();
    let mut sensor_sim = SensorSimulator::new();
    let sensor_sim_nvs = open_sensor_sim_nvs();
    if let Some(nvs) = sensor_sim_nvs.as_ref() {
        if let Err(e) = restore_sensor_sim(nvs, &mut sensor_sim) {
            warn!("Failed to restore sensor simulator state from NVS: {e}");
        }
    }
    if let Err(e) = apply_sensor_outputs(&mut gpio_state, &sensor_sim) {
        warn!("Failed to apply restored sensor simulator GPIO outputs: {e}");
    }
    let mut last_sim_time_us = now_us();

    // UART0 console pins on classic xtensa ESP32 dev boards. The USB serial
    // bridge is normally wired to TX0/RX0, so keep the command protocol there.
    let config = UartConfig::new().baudrate(Hertz(115_200));
    let uart = UartDriver::new(
        peripherals.uart0,
        pins.gpio1,
        pins.gpio3,
        Option::<esp_idf_svc::hal::gpio::Gpio0>::None,
        Option::<esp_idf_svc::hal::gpio::Gpio4>::None,
        &config,
    )?;

    info!("ZeroClaw ESP32 firmware ready on UART0 (115200)");

    let mut buf = [0u8; 512];
    let mut line = Vec::new();

    loop {
        match uart.read(&mut buf, 100) {
            Ok(0) => continue,
            Ok(n) => {
                for &b in &buf[..n] {
                    if b == b'\n' {
                        if !line.is_empty() {
                            let resp = match std::str::from_utf8(&line) {
                                Ok(line_str) => handle_request(
                                    line_str,
                                    &mut gpio_state,
                                    &mut sensor_sim,
                                    sensor_sim_nvs.as_ref(),
                                ),
                                Err(e) => {
                                    Response::error(default_id(), format!("Invalid UTF-8: {e}"))
                                }
                            };
                            write_response(&uart, &resp);
                            line.clear();
                        }
                    } else {
                        line.push(b);
                        if line.len() > 400 {
                            line.clear();
                        }
                    }
                }
            }
            Err(_) => {}
        }

        let current_time_us = now_us();
        let elapsed_ms = current_time_us.saturating_sub(last_sim_time_us).max(0) as u64 / 1_000;
        last_sim_time_us = current_time_us;

        if sensor_sim.advance_time(elapsed_ms) {
            let _ = apply_sensor_outputs(&mut gpio_state, &sensor_sim);
        }
    }
}

fn handle_request(
    line: &str,
    gpio_state: &mut GpioState,
    sensor_sim: &mut SensorSimulator,
    sensor_sim_nvs: Option<&EspDefaultNvs>,
) -> Response {
    let req: Request = match serde_json::from_str(line.trim()) {
        Ok(req) => req,
        Err(e) => return Response::error(default_id(), format!("Invalid request: {e}")),
    };
    let id = req.id.clone();

    let result = match req.cmd.as_str() {
        "ping" => Ok(("pong".into(), Some(serde_json::json!({ "cmd": "ping" })))),
        "capabilities" => {
            // Phase C: report GPIO pins and LED pin (matches Arduino protocol)
            let caps = serde_json::json!({
                "gpio": VALID_GPIOS,
                "gpio_read": readable_gpios(),
                "gpio_write": writable_gpios(),
                "input_only": INPUT_ONLY_GPIOS,
                "protected": {
                    "uart0": UART0_GPIOS,
                    "flash": FLASH_GPIOS
                },
                "sensor_sim": {
                    "commands": [
                        "sensor_sim_attach",
                        "sensor_sim_update",
                        "sensor_sim_start",
                        "sensor_sim_stop",
                        "sensor_sim_tick",
                        "sensor_sim_read",
                        "sensor_sim_adc_read",
                        "sensor_sim_list",
                        "sensor_sim_clear"
                    ],
                    "kinds": [
                        "engine_speed",
                        "air_pressure",
                        "fuel_temperature",
                        "oil_pressure",
                        "coolant_temperature",
                        "throttle_position"
                    ]
                },
                "led_pin": 2
            });
            Ok((
                caps.to_string(),
                Some(serde_json::json!({ "cmd": "capabilities" })),
            ))
        }
        "gpio_read" => {
            let pin_num = req.args.get("pin").and_then(|v| v.as_u64()).unwrap_or(0) as i32;
            gpio_read(gpio_state, pin_num).map(|value| {
                (
                    value.to_string(),
                    Some(gpio_debug(gpio_state, "gpio_read", Some(pin_num), None)),
                )
            })
        }
        "gpio_write" => {
            let pin_num = req.args.get("pin").and_then(|v| v.as_u64()).unwrap_or(0) as i32;
            let value = req.args.get("value").and_then(|v| v.as_u64()).unwrap_or(0);
            gpio_write(gpio_state, pin_num, value).map(|()| {
                (
                    "done".into(),
                    Some(gpio_debug(
                        gpio_state,
                        "gpio_write",
                        Some(pin_num),
                        Some(value),
                    )),
                )
            })
        }
        "debug_state" => {
            let state = system_debug(gpio_state, sensor_sim, "debug_state", None, None);
            Ok((state.to_string(), Some(state)))
        }
        "sensor_sim_attach" => {
            let mut attach = || -> anyhow::Result<(String, Option<serde_json::Value>)> {
                validate_sensor_pin(&req.args)?;
                let sensor = sensor_sim.attach(&req.args)?;
                apply_sensor_outputs(gpio_state, sensor_sim)?;
                persist_sensor_sim(sensor_sim_nvs, sensor_sim)?;
                Ok((sensor.to_string(), None))
            };
            attach()
        }
        "sensor_sim_update" => {
            let mut update = || -> anyhow::Result<(String, Option<serde_json::Value>)> {
                validate_sensor_drive_change(&req.args)?;
                let sensor = sensor_sim.update(&req.args)?;
                apply_sensor_outputs(gpio_state, sensor_sim)?;
                persist_sensor_sim(sensor_sim_nvs, sensor_sim)?;
                Ok((sensor.to_string(), None))
            };
            update()
        }
        "sensor_sim_tick" => {
            let mut tick = || -> anyhow::Result<(String, Option<serde_json::Value>)> {
                let snapshot = sensor_sim.tick(&req.args);
                apply_sensor_outputs(gpio_state, sensor_sim)?;
                Ok((snapshot.to_string(), None))
            };
            tick()
        }
        "sensor_sim_start" => {
            let mut start = || -> anyhow::Result<(String, Option<serde_json::Value>)> {
                let snapshot = sensor_sim.start(&req.args);
                persist_sensor_sim(sensor_sim_nvs, sensor_sim)?;
                Ok((snapshot.to_string(), None))
            };
            start()
        }
        "sensor_sim_stop" => {
            let mut stop = || -> anyhow::Result<(String, Option<serde_json::Value>)> {
                let snapshot = sensor_sim.stop();
                persist_sensor_sim(sensor_sim_nvs, sensor_sim)?;
                Ok((snapshot.to_string(), None))
            };
            stop()
        }
        "sensor_sim_read" => sensor_sim
            .read_from_args(&req.args)
            .map(|sensor| (sensor.to_string(), None)),
        "sensor_sim_adc_read" => sensor_sim
            .adc_read_from_args(&req.args)
            .map(|reading| (reading.to_string(), None)),
        "sensor_sim_list" => {
            let snapshot = sensor_sim.snapshot();
            Ok((snapshot.to_string(), None))
        }
        "sensor_sim_clear" => {
            let mut clear = || -> anyhow::Result<(String, Option<serde_json::Value>)> {
                let snapshot = sensor_sim.clear(&req.args);
                persist_sensor_sim(sensor_sim_nvs, sensor_sim)?;
                Ok((snapshot.to_string(), None))
            };
            clear()
        }
        _ => Err(anyhow::anyhow!("Unknown command: {}", req.cmd)),
    };

    match result {
        Ok((r, debug)) => Response {
            id,
            ok: true,
            result: r,
            debug,
            error: None,
        },
        Err(e) => Response {
            id,
            ok: false,
            result: String::new(),
            debug: Some(serde_json::json!({ "cmd": req.cmd, "args": req.args })),
            error: Some(e.to_string()),
        },
    }
}

fn open_sensor_sim_nvs() -> Option<EspDefaultNvs> {
    match EspDefaultNvsPartition::take()
        .and_then(|partition| EspDefaultNvs::new(partition, NVS_NAMESPACE, true))
    {
        Ok(nvs) => Some(nvs),
        Err(e) => {
            warn!("Sensor simulator NVS persistence unavailable: {e}");
            None
        }
    }
}

fn restore_sensor_sim(nvs: &EspDefaultNvs, sensor_sim: &mut SensorSimulator) -> anyhow::Result<()> {
    let Some(len) = nvs.str_len(SENSOR_SIM_NVS_KEY)? else {
        return Ok(());
    };
    if len == 0 {
        return Ok(());
    }
    if len > SENSOR_SIM_MAX_NVS_BYTES {
        anyhow::bail!(
            "Persisted sensor simulator state is too large: {} bytes",
            len
        );
    }

    let mut buf = vec![0; len];
    if let Some(raw) = nvs.get_str(SENSOR_SIM_NVS_KEY, &mut buf)? {
        sensor_sim.restore_persisted(raw)?;
        info!("Restored sensor simulator state from NVS");
    }

    Ok(())
}

fn persist_sensor_sim(
    sensor_sim_nvs: Option<&EspDefaultNvs>,
    sensor_sim: &SensorSimulator,
) -> anyhow::Result<()> {
    let Some(nvs) = sensor_sim_nvs else {
        return Ok(());
    };

    let payload = sensor_sim.persisted_json()?;
    if payload.len() + 1 > SENSOR_SIM_MAX_NVS_BYTES {
        anyhow::bail!(
            "Sensor simulator state is too large to persist: {} bytes",
            payload.len()
        );
    }

    nvs.set_str(SENSOR_SIM_NVS_KEY, &payload)?;
    Ok(())
}

impl Response {
    fn error(id: String, message: String) -> Self {
        Self {
            id,
            ok: false,
            result: String::new(),
            debug: None,
            error: Some(message),
        }
    }
}

fn write_response(uart: &UartDriver<'_>, resp: &Response) {
    if let Ok(out) = serde_json::to_string(resp) {
        let line = format!("{out}\n");
        let mut remaining = line.as_bytes();
        while !remaining.is_empty() {
            match uart.write(remaining) {
                Ok(0) | Err(_) => break,
                Ok(written) => remaining = &remaining[written..],
            }
        }
    }
}

fn gpio_read(gpio_state: &mut GpioState, pin: i32) -> anyhow::Result<u8> {
    validate_read_pin(pin)?;

    if !gpio_state.output_enabled[pin as usize] {
        set_direction(pin, gpio_mode_t_GPIO_MODE_INPUT)?;
    }

    Ok(read_level(pin))
}

fn gpio_write(gpio_state: &mut GpioState, pin: i32, value: u64) -> anyhow::Result<()> {
    validate_write_pin(pin)?;

    let level = u8::from(value != 0);
    set_direction(pin, gpio_mode_t_GPIO_MODE_OUTPUT)?;
    set_level(pin, level)?;

    gpio_state.output_enabled[pin as usize] = true;
    gpio_state.last_written[pin as usize] = Some(level);
    Ok(())
}

fn gpio_debug(
    gpio_state: &GpioState,
    cmd: &str,
    requested_pin: Option<i32>,
    requested_value: Option<u64>,
) -> serde_json::Value {
    let pins = readable_gpios()
        .into_iter()
        .map(|pin| {
            let idx = pin as usize;
            serde_json::json!({
                "pin": pin,
                "level": read_level(pin),
                "output_enabled": gpio_state.output_enabled[idx],
                "last_written": gpio_state.last_written[idx],
                "input_only": INPUT_ONLY_GPIOS.contains(&pin),
            })
        })
        .collect::<Vec<_>>();

    serde_json::json!({
        "cmd": cmd,
        "requested_pin": requested_pin,
        "requested_value": requested_value,
        "pins": pins,
        "protected": {
            "uart0": UART0_GPIOS,
            "flash": FLASH_GPIOS
        },
        "note": "level is gpio_get_level(); output_enabled tracks pins configured by gpio_write"
    })
}

fn system_debug(
    gpio_state: &GpioState,
    sensor_sim: &SensorSimulator,
    cmd: &str,
    requested_pin: Option<i32>,
    requested_value: Option<u64>,
) -> serde_json::Value {
    serde_json::json!({
        "gpio": gpio_debug(gpio_state, cmd, requested_pin, requested_value),
        "sensor_sim": sensor_sim.snapshot(),
    })
}

fn validate_sensor_pin(args: &serde_json::Value) -> anyhow::Result<()> {
    let pin = args
        .get("pin")
        .and_then(|v| v.as_i64())
        .map(|v| v as i32)
        .ok_or_else(|| anyhow::anyhow!("Missing integer 'pin'"))?;
    validate_read_pin(pin)?;

    if args
        .get("drive_gpio")
        .and_then(|v| v.as_bool())
        .unwrap_or(false)
    {
        validate_write_pin(pin)?;
    }

    Ok(())
}

fn validate_sensor_drive_change(args: &serde_json::Value) -> anyhow::Result<()> {
    if args.get("drive_gpio").and_then(|v| v.as_bool()) == Some(true) {
        validate_sensor_pin(args)?;
    }

    Ok(())
}

fn apply_sensor_outputs(
    gpio_state: &mut GpioState,
    sensor_sim: &SensorSimulator,
) -> anyhow::Result<()> {
    for drive in sensor_sim.drive_outputs() {
        gpio_write(gpio_state, drive.pin, u64::from(drive.level))?;
    }

    Ok(())
}

fn validate_read_pin(pin: i32) -> anyhow::Result<()> {
    if !VALID_GPIOS.contains(&pin) {
        anyhow::bail!("GPIO {} is not valid on classic ESP32", pin);
    }
    if is_protected_pin(pin) {
        anyhow::bail!(
            "GPIO {} is protected and cannot be used by this firmware",
            pin
        );
    }
    Ok(())
}

fn validate_write_pin(pin: i32) -> anyhow::Result<()> {
    validate_read_pin(pin)?;
    if INPUT_ONLY_GPIOS.contains(&pin) {
        anyhow::bail!("GPIO {} is input-only on classic ESP32", pin);
    }
    Ok(())
}

fn is_protected_pin(pin: i32) -> bool {
    UART0_GPIOS.contains(&pin) || FLASH_GPIOS.contains(&pin)
}

fn readable_gpios() -> Vec<i32> {
    VALID_GPIOS
        .iter()
        .copied()
        .filter(|pin| !is_protected_pin(*pin))
        .collect()
}

fn writable_gpios() -> Vec<i32> {
    readable_gpios()
        .into_iter()
        .filter(|pin| !INPUT_ONLY_GPIOS.contains(pin))
        .collect()
}

fn set_direction(pin: i32, mode: esp_idf_svc::sys::gpio_mode_t) -> anyhow::Result<()> {
    esp!(unsafe { gpio_set_direction(pin as gpio_num_t, mode) })?;
    Ok(())
}

fn set_level(pin: i32, level: u8) -> anyhow::Result<()> {
    esp!(unsafe { gpio_set_level(pin as gpio_num_t, u32::from(level)) })?;
    Ok(())
}

fn read_level(pin: i32) -> u8 {
    u8::from(unsafe { gpio_get_level(pin as gpio_num_t) } != 0)
}

fn now_us() -> i64 {
    unsafe { esp_timer_get_time() }
}