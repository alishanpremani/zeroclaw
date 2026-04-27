use serde::Serialize;

const ADC_MAX_RAW: u16 = 4095;
const ADC_REFERENCE_VOLTS: f32 = 3.3;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SensorKind {
    EngineSpeed,
    AirPressure,
    FuelTemperature,
    OilPressure,
    CoolantTemperature,
    ThrottlePosition,
}

impl SensorKind {
    pub fn parse(raw: &str) -> anyhow::Result<Self> {
        match raw {
            "engine_speed" | "rpm" => Ok(Self::EngineSpeed),
            "air_pressure" | "manifold_pressure" | "map" => Ok(Self::AirPressure),
            "fuel_temperature" | "fuel_temp" => Ok(Self::FuelTemperature),
            "oil_pressure" => Ok(Self::OilPressure),
            "coolant_temperature" | "coolant_temp" => Ok(Self::CoolantTemperature),
            "throttle_position" | "throttle" => Ok(Self::ThrottlePosition),
            _ => anyhow::bail!(
                "Unknown sensor kind '{}'. Supported: engine_speed, air_pressure, fuel_temperature, oil_pressure, coolant_temperature, throttle_position",
                raw
            ),
        }
    }

    fn defaults(self) -> SensorDefaults {
        match self {
            Self::EngineSpeed => SensorDefaults {
                name: "engine_speed",
                unit: "rpm",
                min: 650.0,
                max: 6500.0,
                value: 900.0,
                step: 125.0,
                threshold: 2500.0,
            },
            Self::AirPressure => SensorDefaults {
                name: "air_pressure",
                unit: "kPa",
                min: 80.0,
                max: 250.0,
                value: 101.3,
                step: 2.5,
                threshold: 140.0,
            },
            Self::FuelTemperature => SensorDefaults {
                name: "fuel_temperature",
                unit: "C",
                min: -20.0,
                max: 120.0,
                value: 25.0,
                step: 1.0,
                threshold: 75.0,
            },
            Self::OilPressure => SensorDefaults {
                name: "oil_pressure",
                unit: "kPa",
                min: 100.0,
                max: 600.0,
                value: 280.0,
                step: 12.0,
                threshold: 180.0,
            },
            Self::CoolantTemperature => SensorDefaults {
                name: "coolant_temperature",
                unit: "C",
                min: 20.0,
                max: 115.0,
                value: 82.0,
                step: 0.8,
                threshold: 100.0,
            },
            Self::ThrottlePosition => SensorDefaults {
                name: "throttle_position",
                unit: "%",
                min: 0.0,
                max: 100.0,
                value: 12.0,
                step: 3.0,
                threshold: 60.0,
            },
        }
    }
}

#[derive(Debug, Clone, Copy)]
struct SensorDefaults {
    name: &'static str,
    unit: &'static str,
    min: f32,
    max: f32,
    value: f32,
    step: f32,
    threshold: f32,
}

#[derive(Debug, Clone, Serialize)]
pub struct SimulatedSensor {
    pub pin: i32,
    pub kind: SensorKind,
    pub name: String,
    pub unit: String,
    pub value: f32,
    pub min: f32,
    pub max: f32,
    pub step: f32,
    pub direction: i8,
    pub enabled: bool,
    pub drive_gpio: bool,
    pub threshold: f32,
}

#[derive(Debug, Serialize)]
struct PersistedSensorSimulator {
    version: u8,
    sensors: Vec<SimulatedSensor>,
    autorun_enabled: bool,
    tick_interval_ms: u64,
}

impl SimulatedSensor {
    fn output_level(&self) -> Option<u8> {
        self.drive_gpio
            .then_some(u8::from(self.value >= self.threshold))
    }

    fn normalized(&self) -> f32 {
        ((self.value - self.min) / (self.max - self.min)).clamp(0.0, 1.0)
    }

    fn adc_raw(&self) -> u16 {
        (self.normalized() * f32::from(ADC_MAX_RAW)).round() as u16
    }

    fn adc_voltage(&self) -> f32 {
        self.normalized() * ADC_REFERENCE_VOLTS
    }

    fn advance(&mut self, ticks: u32) {
        if !self.enabled || self.step == 0.0 {
            return;
        }

        for _ in 0..ticks {
            self.value += self.step * f32::from(self.direction);

            if self.value >= self.max {
                self.value = self.max;
                self.direction = -1;
            } else if self.value <= self.min {
                self.value = self.min;
                self.direction = 1;
            }
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct SensorDrive {
    pub pin: i32,
    pub level: u8,
    pub sensor: String,
    pub value: f32,
    pub unit: String,
    pub threshold: f32,
}

#[derive(Debug, Default)]
pub struct SensorSimulator {
    sensors: Vec<SimulatedSensor>,
    ticks: u64,
    autorun_enabled: bool,
    tick_interval_ms: u64,
    elapsed_since_tick_ms: u64,
}

impl SensorSimulator {
    pub fn new() -> Self {
        Self {
            tick_interval_ms: 500,
            ..Self::default()
        }
    }

    pub fn restore_persisted(&mut self, raw: &str) -> anyhow::Result<()> {
        let persisted: serde_json::Value = serde_json::from_str(raw)?;
        let version = persisted
            .get("version")
            .and_then(|v| v.as_u64())
            .ok_or_else(|| {
                anyhow::anyhow!("Persisted sensor simulator state is missing version")
            })?;
        if version != 1 {
            anyhow::bail!(
                "Unsupported sensor simulator persistence version {}",
                version
            );
        }

        let sensor_values = persisted
            .get("sensors")
            .and_then(|v| v.as_array())
            .ok_or_else(|| {
                anyhow::anyhow!("Persisted sensor simulator state is missing sensors")
            })?;
        let mut sensors = Vec::with_capacity(sensor_values.len());
        for sensor_value in sensor_values {
            let mut sensor = sensor_from_json(sensor_value)?;
            normalize_sensor(&mut sensor)?;
            sensors.push(sensor);
        }

        self.sensors = sensors;
        self.autorun_enabled = persisted
            .get("autorun_enabled")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        self.tick_interval_ms = persisted
            .get("tick_interval_ms")
            .and_then(|v| v.as_u64())
            .unwrap_or(500)
            .clamp(50, 60_000);
        self.elapsed_since_tick_ms = 0;
        self.ticks = 0;

        Ok(())
    }

    pub fn persisted_json(&self) -> anyhow::Result<String> {
        Ok(serde_json::to_string(&PersistedSensorSimulator {
            version: 1,
            sensors: self.sensors.clone(),
            autorun_enabled: self.autorun_enabled,
            tick_interval_ms: self.tick_interval_ms,
        })?)
    }

    pub fn attach(&mut self, args: &serde_json::Value) -> anyhow::Result<serde_json::Value> {
        let pin = required_i32(args, "pin")?;
        let kind = SensorKind::parse(optional_str(args, "kind").unwrap_or("engine_speed"))?;
        let defaults = kind.defaults();

        let min = optional_f32(args, "min").unwrap_or(defaults.min);
        let max = optional_f32(args, "max").unwrap_or(defaults.max);
        if min >= max {
            anyhow::bail!("sensor min must be lower than max");
        }

        let value = optional_f32(args, "value")
            .unwrap_or(defaults.value)
            .clamp(min, max);
        let sensor = SimulatedSensor {
            pin,
            kind,
            name: optional_str(args, "name")
                .unwrap_or(defaults.name)
                .to_string(),
            unit: optional_str(args, "unit")
                .unwrap_or(defaults.unit)
                .to_string(),
            value,
            min,
            max,
            step: optional_f32(args, "step").unwrap_or(defaults.step).abs(),
            direction: 1,
            enabled: optional_bool(args, "enabled").unwrap_or(true),
            drive_gpio: optional_bool(args, "drive_gpio").unwrap_or(false),
            threshold: optional_f32(args, "threshold").unwrap_or(defaults.threshold),
        };

        if let Some(existing) = self.sensors.iter_mut().find(|s| s.pin == pin) {
            *existing = sensor;
        } else {
            self.sensors.push(sensor);
        }

        self.read(pin)
    }

    pub fn update(&mut self, args: &serde_json::Value) -> anyhow::Result<serde_json::Value> {
        let pin = required_i32(args, "pin")?;
        let sensor = self
            .sensors
            .iter_mut()
            .find(|s| s.pin == pin)
            .ok_or_else(|| anyhow::anyhow!("No simulated sensor attached to GPIO {}", pin))?;

        if let Some(value) = optional_f32(args, "value") {
            sensor.value = value.clamp(sensor.min, sensor.max);
        }
        if let Some(step) = optional_f32(args, "step") {
            sensor.step = step.abs();
        }
        if let Some(threshold) = optional_f32(args, "threshold") {
            sensor.threshold = threshold;
        }
        if let Some(enabled) = optional_bool(args, "enabled") {
            sensor.enabled = enabled;
        }
        if let Some(drive_gpio) = optional_bool(args, "drive_gpio") {
            sensor.drive_gpio = drive_gpio;
        }

        self.read(pin)
    }

    pub fn tick(&mut self, args: &serde_json::Value) -> serde_json::Value {
        let count = args
            .get("count")
            .and_then(|v| v.as_u64())
            .unwrap_or(1)
            .clamp(1, 100) as u32;

        self.tick_count(count);
        self.snapshot()
    }

    pub fn start(&mut self, args: &serde_json::Value) -> serde_json::Value {
        if let Some(interval_ms) = args.get("interval_ms").and_then(|v| v.as_u64()) {
            self.tick_interval_ms = interval_ms.clamp(50, 60_000);
        }

        self.autorun_enabled = true;
        self.elapsed_since_tick_ms = 0;
        self.snapshot()
    }

    pub fn stop(&mut self) -> serde_json::Value {
        self.autorun_enabled = false;
        self.snapshot()
    }

    pub fn advance_time(&mut self, elapsed_ms: u64) -> bool {
        if !self.autorun_enabled || self.sensors.is_empty() {
            return false;
        }

        self.elapsed_since_tick_ms = self.elapsed_since_tick_ms.saturating_add(elapsed_ms);
        let ticks = self.elapsed_since_tick_ms / self.tick_interval_ms;
        if ticks == 0 {
            return false;
        }

        self.elapsed_since_tick_ms %= self.tick_interval_ms;
        self.tick_count(ticks.min(100) as u32);
        true
    }

    fn tick_count(&mut self, count: u32) {
        for sensor in &mut self.sensors {
            sensor.advance(count);
        }
        self.ticks += u64::from(count);
    }

    pub fn read(&self, pin: i32) -> anyhow::Result<serde_json::Value> {
        let sensor = self
            .sensors
            .iter()
            .find(|s| s.pin == pin)
            .ok_or_else(|| anyhow::anyhow!("No simulated sensor attached to GPIO {}", pin))?;

        Ok(sensor_to_json(sensor))
    }

    pub fn read_from_args(&self, args: &serde_json::Value) -> anyhow::Result<serde_json::Value> {
        self.read(required_i32(args, "pin")?)
    }

    pub fn adc_read_from_args(
        &self,
        args: &serde_json::Value,
    ) -> anyhow::Result<serde_json::Value> {
        let pin = required_i32(args, "pin")?;
        let sensor =
            self.sensors.iter().find(|s| s.pin == pin).ok_or_else(|| {
                anyhow::anyhow!("No simulated ADC sensor attached to GPIO {}", pin)
            })?;

        Ok(serde_json::json!({
            "pin": sensor.pin,
            "sensor": sensor.name,
            "kind": sensor.kind,
            "value": sensor.value,
            "unit": sensor.unit,
            "adc": adc_json(sensor),
        }))
    }

    pub fn clear(&mut self, args: &serde_json::Value) -> serde_json::Value {
        if let Some(pin) = args.get("pin").and_then(|v| v.as_i64()) {
            self.sensors.retain(|sensor| sensor.pin != pin as i32);
        } else {
            self.sensors.clear();
        }

        self.snapshot()
    }

    pub fn snapshot(&self) -> serde_json::Value {
        serde_json::json!({
            "ticks": self.ticks,
            "autorun": {
                "enabled": self.autorun_enabled,
                "tick_interval_ms": self.tick_interval_ms,
                "elapsed_since_tick_ms": self.elapsed_since_tick_ms
            },
            "sensors": self.sensors.iter().map(sensor_to_json).collect::<Vec<_>>(),
            "supported_kinds": [
                "engine_speed",
                "air_pressure",
                "fuel_temperature",
                "oil_pressure",
                "coolant_temperature",
                "throttle_position"
            ]
            ,
            "adc": {
                "bits": 12,
                "max_raw": ADC_MAX_RAW,
                "reference_voltage": ADC_REFERENCE_VOLTS
            }
        })
    }

    pub fn drive_outputs(&self) -> Vec<SensorDrive> {
        self.sensors
            .iter()
            .filter_map(|sensor| {
                sensor.output_level().map(|level| SensorDrive {
                    pin: sensor.pin,
                    level,
                    sensor: sensor.name.clone(),
                    value: sensor.value,
                    unit: sensor.unit.clone(),
                    threshold: sensor.threshold,
                })
            })
            .collect()
    }
}

fn sensor_to_json(sensor: &SimulatedSensor) -> serde_json::Value {
    serde_json::json!({
        "pin": sensor.pin,
        "kind": sensor.kind,
        "name": sensor.name,
        "unit": sensor.unit,
        "value": sensor.value,
        "min": sensor.min,
        "max": sensor.max,
        "step": sensor.step,
        "direction": sensor.direction,
        "enabled": sensor.enabled,
        "drive_gpio": sensor.drive_gpio,
        "threshold": sensor.threshold,
        "output_level": sensor.output_level(),
        "adc": adc_json(sensor),
    })
}

fn normalize_sensor(sensor: &mut SimulatedSensor) -> anyhow::Result<()> {
    if sensor.min >= sensor.max {
        anyhow::bail!(
            "Persisted sensor on GPIO {} has min greater than or equal to max",
            sensor.pin
        );
    }

    sensor.value = sensor.value.clamp(sensor.min, sensor.max);
    sensor.step = sensor.step.abs();
    if sensor.direction != -1 && sensor.direction != 1 {
        sensor.direction = 1;
    }

    Ok(())
}

fn sensor_from_json(value: &serde_json::Value) -> anyhow::Result<SimulatedSensor> {
    let pin = required_i32(value, "pin")?;
    let kind = SensorKind::parse(optional_str(value, "kind").unwrap_or("engine_speed"))?;
    let defaults = kind.defaults();

    let min = optional_f32(value, "min").unwrap_or(defaults.min);
    let max = optional_f32(value, "max").unwrap_or(defaults.max);
    let sensor = SimulatedSensor {
        pin,
        kind,
        name: optional_str(value, "name")
            .unwrap_or(defaults.name)
            .to_string(),
        unit: optional_str(value, "unit")
            .unwrap_or(defaults.unit)
            .to_string(),
        value: optional_f32(value, "value").unwrap_or(defaults.value),
        min,
        max,
        step: optional_f32(value, "step").unwrap_or(defaults.step),
        direction: value
            .get("direction")
            .and_then(|v| v.as_i64())
            .unwrap_or(1)
            .clamp(-1, 1) as i8,
        enabled: optional_bool(value, "enabled").unwrap_or(true),
        drive_gpio: optional_bool(value, "drive_gpio").unwrap_or(false),
        threshold: optional_f32(value, "threshold").unwrap_or(defaults.threshold),
    };

    Ok(sensor)
}

fn adc_json(sensor: &SimulatedSensor) -> serde_json::Value {
    serde_json::json!({
        "bits": 12,
        "raw": sensor.adc_raw(),
        "max_raw": ADC_MAX_RAW,
        "voltage": sensor.adc_voltage(),
        "reference_voltage": ADC_REFERENCE_VOLTS,
        "normalized": sensor.normalized(),
        "simulated": true,
    })
}

fn required_i32(args: &serde_json::Value, key: &str) -> anyhow::Result<i32> {
    args.get(key)
        .and_then(|v| v.as_i64())
        .map(|v| v as i32)
        .ok_or_else(|| anyhow::anyhow!("Missing integer '{}'", key))
}

fn optional_f32(args: &serde_json::Value, key: &str) -> Option<f32> {
    args.get(key).and_then(|v| v.as_f64()).map(|v| v as f32)
}

fn optional_bool(args: &serde_json::Value, key: &str) -> Option<bool> {
    args.get(key).and_then(|v| v.as_bool())
}

fn optional_str<'a>(args: &'a serde_json::Value, key: &str) -> Option<&'a str> {
    args.get(key).and_then(|v| v.as_str())
}
