"""Adds support for smart (PID) thermostat units.
For more details about this platform, please refer to the documentation at
https://github.com/ScratMan/HASmartThermostat"""

import asyncio
import logging
import time
from abc import ABC
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_HVAC_MODES,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_PRESET_MODE,
    ATTR_TARGET_TEMP_STEP,
    PLATFORM_SCHEMA,
    PRESET_ACTIVITY,
    PRESET_AWAY,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_HOME,
    PRESET_NONE,
    PRESET_SLEEP,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.components.fan import ATTR_PERCENTAGE, FanEntityFeature
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.fan import SERVICE_TURN_ON as SERVICE_TURN_FAN_ON
from homeassistant.components.input_number import DOMAIN as INPUT_NUMBER_DOMAIN
from homeassistant.components.light import (
    ATTR_BRIGHTNESS_PCT,
    ATTR_SUPPORTED_COLOR_MODES,
    brightness_supported,
)
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.light import SERVICE_TURN_ON as SERVICE_TURN_LIGHT_ON
from homeassistant.components.number.const import ATTR_VALUE, SERVICE_SET_VALUE
from homeassistant.components.number.const import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.valve import (
    ATTR_POSITION,
    SERVICE_CLOSE_VALVE,
    SERVICE_OPEN_VALVE,
    SERVICE_SET_VALVE_POSITION,
    ValveEntityFeature,
)
from homeassistant.components.valve import DOMAIN as VALVE_DOMAIN
from homeassistant.components.valve.const import ValveState
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_NAME,
    CONF_UNIQUE_ID,
    EVENT_HOMEASSISTANT_STARTED,
    PRECISION_HALVES,
    PRECISION_TENTHS,
    PRECISION_WHOLE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import (
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
    split_entity_id,
)
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_state_report_event,
    async_track_time_interval,
)
from homeassistant.helpers.reload import async_setup_reload_service
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import slugify

from . import const, pid_controller
from .const import DOMAIN, PLATFORMS

_LOGGER = logging.getLogger(__name__)

# Home Assistant 2026.11 replaced the temperature_unit, current_temperature and
# target_temperature properties with their native_* equivalents.
_HAS_NATIVE_TEMPERATURE_PROPERTIES = hasattr(ClimateEntity, "native_temperature_unit")

_DURATION_KEYS = (
    const.CONF_MIN_CYCLE_DURATION,
    const.CONF_MIN_OFF_CYCLE_DURATION,
    const.CONF_MIN_CYCLE_DURATION_PID_OFF,
    const.CONF_MIN_OFF_CYCLE_DURATION_PID_OFF,
    const.CONF_MIN_CYCLE_DURATION_COOL,
    const.CONF_MIN_OFF_CYCLE_DURATION_COOL,
    const.CONF_MIN_CYCLE_DURATION_PID_OFF_COOL,
    const.CONF_MIN_OFF_CYCLE_DURATION_PID_OFF_COOL,
    const.CONF_KEEP_ALIVE,
    const.CONF_SAMPLING_PERIOD,
    const.CONF_SENSOR_STALL,
    const.CONF_PWM,
    const.CONF_PWM_COOL,
    const.CONF_LOOKBACK,
    const.CONF_DERIVATIVE_FILTER,
)


def _as_timedelta(value: Any) -> timedelta | None:
    """Normalize YAML and config-flow duration values."""
    if value is None:
        return None
    if isinstance(value, timedelta):
        return value
    if isinstance(value, dict):
        return timedelta(
            **{key: item for key, item in value.items() if item is not None}
        )
    return value


def _entity_ids(value: str | list[str] | None) -> list[str] | None:
    """Normalize single entity IDs and entity lists."""
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    return list(value)


def _normalize_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize config entry and YAML configuration values."""
    normalized: dict[str, Any] = {}

    # Flatten section sub-dictionaries from Config Flow
    for key, value in config.items():
        if isinstance(value, dict) and key not in _DURATION_KEYS:
            normalized.update(value)
        else:
            normalized[key] = value

    # Normalize durations
    for key in _DURATION_KEYS:
        if key in normalized:
            normalized[key] = _as_timedelta(normalized[key])

    return normalized


def _get_with_default(config: Mapping[str, Any], key: str, default: Any) -> Any:
    """Return configured value or fallback default if missing or None."""
    val = config.get(key)
    return default if val is None else val


def _build_parameters(hass: HomeAssistant, config: Mapping[str, Any]) -> dict[str, Any]:
    """Build SmartThermostat constructor parameters from configuration."""
    normalized = _normalize_config(config)
    return {
        # Core identification
        "name": _get_with_default(normalized, CONF_NAME, const.DEFAULT_NAME),
        "unique_id": normalized.get(CONF_UNIQUE_ID),
        "heater_entity_id": normalized.get(const.CONF_HEATER),
        "cooler_entity_id": normalized.get(const.CONF_COOLER),
        "invert_heater": _get_with_default(normalized, const.CONF_INVERT_HEATER, False),
        "sensor_entity_id": normalized.get(const.CONF_SENSOR),
        "ext_sensor_entity_id": normalized.get(const.CONF_OUTDOOR_SENSOR),
        # Temperatures & tolerances
        "min_temp": _get_with_default(
            normalized, const.CONF_MIN_TEMP, const.DEFAULT_MIN_TEMP
        ),
        "max_temp": _get_with_default(
            normalized, const.CONF_MAX_TEMP, const.DEFAULT_MAX_TEMP
        ),
        "target_temp": _get_with_default(
            normalized, const.CONF_TARGET_TEMP, const.DEFAULT_TARGET_TEMP
        ),
        "precision": normalized.get(const.CONF_PRECISION),
        "target_temp_step": normalized.get(const.CONF_TARGET_TEMP_STEP),
        "hot_tolerance": _get_with_default(
            normalized, const.CONF_HOT_TOLERANCE, const.DEFAULT_TOLERANCE
        ),
        "cold_tolerance": _get_with_default(
            normalized, const.CONF_COLD_TOLERANCE, const.DEFAULT_TOLERANCE
        ),
        # Modes & behavior
        "ac_mode": _get_with_default(normalized, const.CONF_AC_MODE, False),
        "force_off_state": _get_with_default(
            normalized, const.CONF_FORCE_OFF_STATE, True
        ),
        "force_pwm_mode": _get_with_default(
            normalized, const.CONF_FORCE_PWM_MODE, const.DEFAULT_FORCE_PWM_MODE
        ),
        # Durations with mandatory defaults
        "min_cycle_duration": _get_with_default(
            normalized,
            const.CONF_MIN_CYCLE_DURATION,
            cv.time_period(const.DEFAULT_MIN_CYCLE_DURATION),
        ),
        "keep_alive": _get_with_default(
            normalized, const.CONF_KEEP_ALIVE, cv.time_period(const.DEFAULT_KEEP_ALIVE)
        ),
        "sampling_period": _get_with_default(
            normalized,
            const.CONF_SAMPLING_PERIOD,
            cv.time_period(const.DEFAULT_SAMPLING_PERIOD),
        ),
        "sensor_stall": _get_with_default(
            normalized,
            const.CONF_SENSOR_STALL,
            cv.time_period(const.DEFAULT_SENSOR_STALL),
        ),
        "pwm": _get_with_default(
            normalized, const.CONF_PWM, cv.time_period(const.DEFAULT_PWM)
        ),
        "lookback": _get_with_default(
            normalized, const.CONF_LOOKBACK, cv.time_period(const.DEFAULT_LOOKBACK)
        ),
        "derivative_filter": _get_with_default(
            normalized,
            const.CONF_DERIVATIVE_FILTER,
            cv.time_period(const.DEFAULT_DERIVATIVE_FILTER),
        ),
        "output_deadband": _get_with_default(
            normalized, const.CONF_OUTPUT_DEADBAND, const.DEFAULT_OUTPUT_DEADBAND
        ),
        "error_deadband": _get_with_default(
            normalized, const.CONF_ERROR_DEADBAND, const.DEFAULT_ERROR_DEADBAND
        ),
        # Optional durations (can legitimately be None)
        "min_off_cycle_duration": normalized.get(const.CONF_MIN_OFF_CYCLE_DURATION),
        "min_cycle_duration_pid_off": normalized.get(
            const.CONF_MIN_CYCLE_DURATION_PID_OFF
        ),
        "min_off_cycle_duration_pid_off": normalized.get(
            const.CONF_MIN_OFF_CYCLE_DURATION_PID_OFF
        ),
        "min_cycle_duration_cool": normalized.get(const.CONF_MIN_CYCLE_DURATION_COOL),
        "min_off_cycle_duration_cool": normalized.get(
            const.CONF_MIN_OFF_CYCLE_DURATION_COOL
        ),
        "min_cycle_duration_pid_off_cool": normalized.get(
            const.CONF_MIN_CYCLE_DURATION_PID_OFF_COOL
        ),
        "min_off_cycle_duration_pid_off_cool": normalized.get(
            const.CONF_MIN_OFF_CYCLE_DURATION_PID_OFF_COOL
        ),
        "pwm_cool": normalized.get(const.CONF_PWM_COOL),
        # Output & Safety
        "output_safety": _get_with_default(
            normalized, const.CONF_OUTPUT_SAFETY, const.DEFAULT_OUTPUT_SAFETY
        ),
        "allow_negative_integral": _get_with_default(
            normalized,
            const.CONF_ALLOW_NEGATIVE_INTEGRAL,
            const.DEFAULT_ALLOW_NEGATIVE_INTEGRAL,
        ),
        "initial_hvac_mode": normalized.get(const.CONF_INITIAL_HVAC_MODE),
        "preset_sync_mode": _get_with_default(
            normalized, const.CONF_PRESET_SYNC_MODE, const.DEFAULT_PRESET_SYNC_MODE
        ),
        # Presets (Optional)
        "away_temp": normalized.get(const.CONF_AWAY_TEMP),
        "eco_temp": normalized.get(const.CONF_ECO_TEMP),
        "boost_temp": normalized.get(const.CONF_BOOST_TEMP),
        "comfort_temp": normalized.get(const.CONF_COMFORT_TEMP),
        "home_temp": normalized.get(const.CONF_HOME_TEMP),
        "sleep_temp": normalized.get(const.CONF_SLEEP_TEMP),
        "activity_temp": normalized.get(const.CONF_ACTIVITY_TEMP),
        # System unit & precision
        "precision": normalized.get(const.CONF_PRECISION),
        "target_temp_step": normalized.get(const.CONF_TARGET_TEMP_STEP),
        "unit": hass.config.units.temperature_unit,
        "output_precision": _get_with_default(
            normalized, const.CONF_OUTPUT_PRECISION, const.DEFAULT_OUTPUT_PRECISION
        ),
        "output_min": _get_with_default(
            normalized, const.CONF_OUTPUT_MIN, const.DEFAULT_OUTPUT_MIN
        ),
        "output_max": _get_with_default(
            normalized, const.CONF_OUTPUT_MAX, const.DEFAULT_OUTPUT_MAX
        ),
        # Output clamps (Can be numeric, entity_id, or None)
        "output_clamp_low": normalized.get(const.CONF_OUT_CLAMP_LOW),
        "output_clamp_high": normalized.get(const.CONF_OUT_CLAMP_HIGH),
        "output_min_cool": normalized.get(const.CONF_OUTPUT_MIN_COOL),
        "output_max_cool": normalized.get(const.CONF_OUTPUT_MAX_COOL),
        "output_clamp_low_cool": normalized.get(const.CONF_OUT_CLAMP_LOW_COOL),
        "output_clamp_high_cool": normalized.get(const.CONF_OUT_CLAMP_HIGH_COOL),
        # Heat PID gains
        "kp": _get_with_default(normalized, const.CONF_KP, const.DEFAULT_KP),
        "ki": _get_with_default(normalized, const.CONF_KI, const.DEFAULT_KI),
        "kd": _get_with_default(normalized, const.CONF_KD, const.DEFAULT_KD),
        "ke": _get_with_default(normalized, const.CONF_KE, const.DEFAULT_KE),
        # Cool PID gains (Optional)
        "kp_cool": normalized.get(const.CONF_KP_COOL),
        "ki_cool": normalized.get(const.CONF_KI_COOL),
        "kd_cool": normalized.get(const.CONF_KD_COOL),
        "ke_cool": normalized.get(const.CONF_KE_COOL),
        # Tuning & Flags
        "boost_pid_off": _get_with_default(normalized, const.CONF_BOOST_PID_OFF, False),
        "overshoot_protection": _get_with_default(
            normalized,
            const.CONF_OVERSHOOT_PROTECTION,
            const.DEFAULT_OVERSHOOT_PROTECTION,
        ),
        "autotune": _get_with_default(
            normalized, const.CONF_AUTOTUNE, const.DEFAULT_AUTOTUNE
        ),
        "noiseband": _get_with_default(
            normalized, const.CONF_NOISEBAND, const.DEFAULT_NOISEBAND
        ),
        const.CONF_DEBUG: _get_with_default(normalized, const.CONF_DEBUG, False),
    }


def _register_entity_services(platform: entity_platform.EntityPlatform) -> None:
    """Register smart thermostat entity services."""
    platform.async_register_entity_service(
        "set_pid_gain",
        {  # type: ignore[attr-defined]
            vol.Optional("kp"): vol.Coerce(float),
            vol.Optional("ki"): vol.Coerce(float),
            vol.Optional("kd"): vol.Coerce(float),
            vol.Optional("ke"): vol.Coerce(float),
            vol.Optional("kp_cool"): vol.Coerce(float),
            vol.Optional("ki_cool"): vol.Coerce(float),
            vol.Optional("kd_cool"): vol.Coerce(float),
            vol.Optional("ke_cool"): vol.Coerce(float),
        },
        "async_set_pid",
    )
    platform.async_register_entity_service(
        "set_pid_mode",
        {  # type: ignore[attr-defined]
            vol.Required("mode"): vol.In(["auto", "off"]),
        },
        "async_set_pid_mode",
    )
    platform.async_register_entity_service(
        "set_preset_temp",
        {  # type: ignore[attr-defined]
            vol.Optional("away_temp"): vol.Coerce(float),
            vol.Optional("away_temp_disable"): vol.Coerce(bool),
            vol.Optional("eco_temp"): vol.Coerce(float),
            vol.Optional("eco_temp_disable"): vol.Coerce(bool),
            vol.Optional("boost_temp"): vol.Coerce(float),
            vol.Optional("boost_temp_disable"): vol.Coerce(bool),
            vol.Optional("comfort_temp"): vol.Coerce(float),
            vol.Optional("comfort_temp_disable"): vol.Coerce(bool),
            vol.Optional("home_temp"): vol.Coerce(float),
            vol.Optional("home_temp_disable"): vol.Coerce(bool),
            vol.Optional("sleep_temp"): vol.Coerce(float),
            vol.Optional("sleep_temp_disable"): vol.Coerce(bool),
            vol.Optional("activity_temp"): vol.Coerce(float),
            vol.Optional("activity_temp_disable"): vol.Coerce(bool),
        },
        "async_set_preset_temp",
    )
    platform.async_register_entity_service(
        "clear_integral",
        {  # type: ignore[attr-defined]
            vol.Optional("value", default=0.0): vol.Coerce(float),
        },
        "clear_integral",
    )
    platform.async_register_entity_service(
        "set_derivative_filter",
        {
            vol.Required("derivative_filter"): vol.All(
                cv.time_period, cv.positive_timedelta
            ),
        },
        "async_set_derivative_filter",
    )


async def _async_setup_config(
    hass: HomeAssistant,
    config: Mapping[str, Any],
    unique_id: str | None,
    async_add_entities: AddEntitiesCallback | AddConfigEntryEntitiesCallback,
) -> None:
    """Set up smart thermostat entities from YAML or config entry."""
    parameters = _build_parameters(hass, config)
    if unique_id is not None:
        parameters["unique_id"] = unique_id
    async_add_entities([SmartThermostat(**parameters)])

    platform = entity_platform.current_platform.get()
    if platform is not None:
        _register_entity_services(platform)


PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(
    {
        vol.Optional(const.CONF_HEATER): cv.entity_ids,
        vol.Optional(const.CONF_COOLER): cv.entity_ids,
        vol.Required(const.CONF_INVERT_HEATER, default=False): cv.boolean,
        vol.Required(const.CONF_SENSOR): cv.entity_id,
        vol.Optional(const.CONF_OUTDOOR_SENSOR): cv.entity_id,
        vol.Optional(const.CONF_AC_MODE): cv.boolean,
        vol.Optional(const.CONF_FORCE_OFF_STATE, default=True): cv.boolean,
        vol.Optional(
            const.CONF_FORCE_PWM_MODE, default=const.DEFAULT_FORCE_PWM_MODE
        ): cv.boolean,
        vol.Optional(const.CONF_MAX_TEMP): vol.Coerce(float),
        vol.Optional(const.CONF_MIN_TEMP): vol.Coerce(float),
        vol.Optional(CONF_NAME, default=const.DEFAULT_NAME): cv.string,
        vol.Optional(CONF_UNIQUE_ID, default="none"): cv.string,
        vol.Optional(const.CONF_TARGET_TEMP): vol.Coerce(float),
        vol.Optional(
            const.CONF_HOT_TOLERANCE, default=const.DEFAULT_TOLERANCE
        ): vol.Coerce(float),
        vol.Optional(
            const.CONF_COLD_TOLERANCE, default=const.DEFAULT_TOLERANCE
        ): vol.Coerce(float),
        vol.Optional(
            const.CONF_MIN_CYCLE_DURATION, default=const.DEFAULT_MIN_CYCLE_DURATION
        ): vol.All(cv.time_period, cv.positive_timedelta),
        vol.Optional(const.CONF_MIN_OFF_CYCLE_DURATION): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(const.CONF_MIN_CYCLE_DURATION_PID_OFF): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(const.CONF_MIN_OFF_CYCLE_DURATION_PID_OFF): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(const.CONF_MIN_CYCLE_DURATION_COOL): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(const.CONF_MIN_OFF_CYCLE_DURATION_COOL): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(const.CONF_MIN_CYCLE_DURATION_PID_OFF_COOL): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(const.CONF_MIN_OFF_CYCLE_DURATION_PID_OFF_COOL): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Required(const.CONF_KEEP_ALIVE): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(
            const.CONF_ERROR_DEADBAND,
            default=const.DEFAULT_ERROR_DEADBAND,
        ): vol.Coerce(float),
        vol.Optional(
            const.CONF_OUTPUT_DEADBAND,
            default=const.DEFAULT_OUTPUT_DEADBAND,
        ): vol.Coerce(float),
        vol.Optional(
            const.CONF_SAMPLING_PERIOD, default=const.DEFAULT_SAMPLING_PERIOD
        ): vol.All(cv.time_period, cv.positive_timedelta),
        vol.Optional(
            const.CONF_SENSOR_STALL, default=const.DEFAULT_SENSOR_STALL
        ): vol.All(cv.time_period, cv.positive_timedelta),
        vol.Optional(
            const.CONF_OUTPUT_SAFETY, default=const.DEFAULT_OUTPUT_SAFETY
        ): vol.Coerce(float),
        vol.Optional(
            const.CONF_OVERSHOOT_PROTECTION,
            default=const.DEFAULT_OVERSHOOT_PROTECTION,
        ): cv.boolean,
        vol.Optional(const.CONF_INITIAL_HVAC_MODE): vol.In(
            [HVACMode.COOL, HVACMode.HEAT, HVACMode.OFF]
        ),
        vol.Optional(
            const.CONF_PRESET_SYNC_MODE, default=const.DEFAULT_PRESET_SYNC_MODE
        ): vol.In(["sync", "none"]),
        vol.Optional(const.CONF_AWAY_TEMP): vol.Coerce(float),
        vol.Optional(const.CONF_ECO_TEMP): vol.Coerce(float),
        vol.Optional(const.CONF_BOOST_TEMP): vol.Coerce(float),
        vol.Optional(const.CONF_COMFORT_TEMP): vol.Coerce(float),
        vol.Optional(const.CONF_HOME_TEMP): vol.Coerce(float),
        vol.Optional(const.CONF_SLEEP_TEMP): vol.Coerce(float),
        vol.Optional(const.CONF_ACTIVITY_TEMP): vol.Coerce(float),
        vol.Optional(const.CONF_PRECISION): vol.In(
            [PRECISION_TENTHS, PRECISION_HALVES, PRECISION_WHOLE]
        ),
        vol.Optional(const.CONF_TARGET_TEMP_STEP): vol.In(
            [PRECISION_TENTHS, PRECISION_HALVES, PRECISION_WHOLE]
        ),
        vol.Optional(
            const.CONF_OUTPUT_PRECISION, default=const.DEFAULT_OUTPUT_PRECISION
        ): vol.Coerce(int),
        vol.Optional(
            const.CONF_OUTPUT_MIN, default=const.DEFAULT_OUTPUT_MIN
        ): vol.Coerce(float),
        vol.Optional(
            const.CONF_OUTPUT_MAX, default=const.DEFAULT_OUTPUT_MAX
        ): vol.Coerce(float),
        vol.Optional(const.CONF_OUT_CLAMP_LOW): vol.Maybe(
            vol.Any(vol.Coerce(float), cv.entity_id)
        ),
        vol.Optional(const.CONF_OUT_CLAMP_HIGH): vol.Maybe(
            vol.Any(vol.Coerce(float), cv.entity_id)
        ),
        vol.Optional(const.CONF_OUTPUT_MIN_COOL): vol.Coerce(float),
        vol.Optional(const.CONF_OUTPUT_MAX_COOL): vol.Coerce(float),
        vol.Optional(const.CONF_OUT_CLAMP_LOW_COOL): vol.Maybe(
            vol.Any(vol.Coerce(float), cv.entity_id)
        ),
        vol.Optional(const.CONF_OUT_CLAMP_HIGH_COOL): vol.Maybe(
            vol.Any(vol.Coerce(float), cv.entity_id)
        ),
        vol.Optional(const.CONF_KP, default=const.DEFAULT_KP): vol.Coerce(float),
        vol.Optional(const.CONF_KI, default=const.DEFAULT_KI): vol.Coerce(float),
        vol.Optional(const.CONF_KD, default=const.DEFAULT_KD): vol.Coerce(float),
        vol.Optional(const.CONF_KE, default=const.DEFAULT_KE): vol.Coerce(float),
        vol.Optional(const.CONF_PWM, default=const.DEFAULT_PWM): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(const.CONF_KP_COOL): vol.Coerce(float),
        vol.Optional(const.CONF_KI_COOL): vol.Coerce(float),
        vol.Optional(const.CONF_KD_COOL): vol.Coerce(float),
        vol.Optional(const.CONF_KE_COOL): vol.Coerce(float),
        vol.Optional(const.CONF_PWM_COOL): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(
            const.CONF_ALLOW_NEGATIVE_INTEGRAL,
            default=const.DEFAULT_ALLOW_NEGATIVE_INTEGRAL,
        ): cv.boolean,
        vol.Optional(const.CONF_BOOST_PID_OFF, default=False): cv.boolean,
        vol.Optional(const.CONF_AUTOTUNE, default=const.DEFAULT_AUTOTUNE): cv.string,
        vol.Optional(const.CONF_NOISEBAND, default=const.DEFAULT_NOISEBAND): vol.Coerce(
            float
        ),
        vol.Optional(const.CONF_LOOKBACK, default=const.DEFAULT_LOOKBACK): vol.All(
            cv.time_period, cv.positive_timedelta
        ),
        vol.Optional(const.CONF_DEBUG, default=False): cv.boolean,
        vol.Optional(
            const.CONF_DERIVATIVE_FILTER, default=const.DEFAULT_DERIVATIVE_FILTER
        ): vol.All(cv.time_period, cv.positive_timedelta),
    }
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up smart thermostat from a config entry."""
    await _async_setup_config(
        hass,
        config_entry.options,
        config_entry.entry_id,
        async_add_entities,
    )


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the smart thermostat platform from YAML."""
    await async_setup_reload_service(hass, DOMAIN, PLATFORMS)
    await _async_setup_config(
        hass,
        config,
        config.get(CONF_UNIQUE_ID),
        async_add_entities,
    )


class SmartThermostat(ClimateEntity, RestoreEntity, ABC):
    """Representation of a Smart Thermostat device."""

    def __init__(self, **kwargs):
        """Initialize the thermostat."""
        self._name = kwargs["name"]
        self._unique_id = kwargs.get("unique_id") or "none"
        self._heater_entity_id = kwargs.get("heater_entity_id") or []
        self._cooler_entity_id = kwargs.get("cooler_entity_id") or []
        self._heater_polarity_invert = kwargs["invert_heater"]
        self._sensor_entity_id = kwargs.get("sensor_entity_id", "")
        self._ext_sensor_entity_id = kwargs.get("ext_sensor_entity_id", "")

        if self._unique_id == "none":
            self._unique_id = slugify(f"{DOMAIN}_{self._name}_{self._heater_entity_id}")

        self._ac_mode = kwargs["ac_mode"]
        self._force_off_state = kwargs["force_off_state"]
        self._force_pwm_mode = kwargs["force_pwm_mode"]

        # Safe conversion of mandatory durational parameters
        self._keep_alive = kwargs["keep_alive"]
        self._sampling_period = kwargs["sampling_period"]
        self._sensor_stall = kwargs["sensor_stall"].total_seconds()
        self._pwm = kwargs["pwm"].total_seconds()
        self._lookback = kwargs["lookback"].total_seconds()

        self._derivative_filter = kwargs["derivative_filter"]
        self._derivative_filter_seconds = self._derivative_filter.total_seconds()

        self._output_deadband = float(kwargs["output_deadband"])
        self._error_deadband = float(kwargs["error_deadband"])
        self._allow_negative_integral = kwargs["allow_negative_integral"]

        self._output_safety = kwargs["output_safety"]
        self._hvac_mode = kwargs.get("initial_hvac_mode")
        self._saved_target_temp = kwargs.get("target_temp") or kwargs.get("away_temp")
        temp_precision = kwargs.get("precision")
        self._temp_precision = (
            float(temp_precision) if temp_precision is not None else None
        )
        target_temperature_step = kwargs.get("target_temp_step")
        self._target_temperature_step = (
            float(target_temperature_step)
            if target_temperature_step is not None
            else None
        )
        self._debug = kwargs["debug"]

        # Timers state tracking
        self._last_switch_cycle_time = None
        self._last_switch_cycle_timestamp = None
        self._last_switch_state = None
        self._last_analog_state = None
        self._last_analog_cycle_time = None
        self._last_sent_analog_value = None

        # Mandatory / Optional cycle durations
        self._min_on_cycle_duration_pid_on = kwargs["min_cycle_duration"]
        self._min_off_cycle_duration_pid_on = kwargs.get("min_off_cycle_duration")
        self._min_on_cycle_duration_pid_off = kwargs.get("min_cycle_duration_pid_off")
        self._min_off_cycle_duration_pid_off = kwargs.get(
            "min_off_cycle_duration_pid_off"
        )

        self._min_on_cycle_duration_pid_on_cool = kwargs.get("min_cycle_duration_cool")
        self._min_off_cycle_duration_pid_on_cool = kwargs.get(
            "min_off_cycle_duration_cool"
        )
        self._min_on_cycle_duration_pid_off_cool = kwargs.get(
            "min_cycle_duration_pid_off_cool"
        )
        self._min_off_cycle_duration_pid_off_cool = kwargs.get(
            "min_off_cycle_duration_pid_off_cool"
        )

        self._active = False
        self._trigger_source = None
        self._current_temp = None
        self._cur_temp_time = None
        self._previous_temp = None
        self._previous_temp_time = None
        self._last_pid_calc_time = None
        self._ext_temp = None
        self._temp_lock = asyncio.Lock()

        self._min_temp = kwargs["min_temp"]
        self._max_temp = kwargs["max_temp"]
        self._target_temp = kwargs["target_temp"]
        self._unit = kwargs.get("unit")

        self._support_flags = ClimateEntityFeature.TARGET_TEMPERATURE
        self._support_flags |= ClimateEntityFeature.TURN_OFF
        self._support_flags |= ClimateEntityFeature.TURN_ON
        self._attr_preset_mode = "none"

        # Presets (Optional)
        self._away_temp = kwargs.get("away_temp")
        self._eco_temp = kwargs.get("eco_temp")
        self._boost_temp = kwargs.get("boost_temp")
        self._comfort_temp = kwargs.get("comfort_temp")
        self._home_temp = kwargs.get("home_temp")
        self._sleep_temp = kwargs.get("sleep_temp")
        self._activity_temp = kwargs.get("activity_temp")
        self._preset_sync_mode = kwargs["preset_sync_mode"]

        if any(
            temp is not None
            for temp in [
                self._away_temp,
                self._eco_temp,
                self._boost_temp,
                self._comfort_temp,
                self._home_temp,
                self._sleep_temp,
                self._activity_temp,
            ]
        ):
            self._support_flags |= ClimateEntityFeature.PRESET_MODE

        self._output_precision = int(kwargs["output_precision"])
        self._output_min = abs(kwargs["output_min"])
        self._output_max = abs(kwargs["output_max"])

        self._output_clamp_low = (
            self._output_min
            if kwargs.get("output_clamp_low") is None
            else kwargs["output_clamp_low"]
        )
        self._output_clamp_high = (
            self._output_max
            if kwargs.get("output_clamp_high") is None
            else kwargs["output_clamp_high"]
        )

        out_min_cool = kwargs.get("output_min_cool")
        self._output_min_cool = -abs(out_min_cool) if out_min_cool is not None else None
        out_max_cool = kwargs.get("output_max_cool")
        self._output_max_cool = -abs(out_max_cool) if out_max_cool is not None else None

        out_clamp_low_cool = kwargs.get("output_clamp_low_cool")
        self._output_clamp_low_cool = (
            -abs(out_clamp_low_cool)
            if isinstance(out_clamp_low_cool, (int, float))
            else out_clamp_low_cool
        )
        out_clamp_high_cool = kwargs.get("output_clamp_high_cool")
        self._output_clamp_high_cool = (
            -abs(out_clamp_high_cool)
            if isinstance(out_clamp_high_cool, (int, float))
            else out_clamp_high_cool
        )

        self._difference = self._output_max - self._output_min
        self._pid_out_min = self._pid_clamp_low = self.__clamp_low_value__ = (
            self.__clamp_low_value_cool__
        ) = self._output_min
        self._pid_out_max = self._pid_clamp_high = self.__clamp_high_value__ = (
            self.__clamp_high_value_cool__
        ) = self._output_max

        if self._heater_entity_id and self._cooler_entity_id:
            self._attr_hvac_modes = [HVACMode.HEAT, HVACMode.COOL, HVACMode.OFF]
        elif self._ac_mode or self._cooler_entity_id:
            self._attr_hvac_modes = [HVACMode.COOL, HVACMode.OFF]
            self._ac_mode = True
        elif self._heater_entity_id:
            self._attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
        else:
            _LOGGER.error(
                "%s: No heater or cooler entity defined, thermostat will not function",
                self.entity_id,
            )
            self._attr_hvac_modes = [HVACMode.OFF]
            self._pid_out_min = 0
            self._pid_out_max = 0
            self._ac_mode = False

        self._last_active_hvac = None
        self._pid_mode = "auto"

        # Mandatory Heat Gains
        self._kp = kwargs["kp"]
        self._ki = kwargs["ki"]
        self._kd = kwargs["kd"]
        self._ke = kwargs["ke"]

        # Optional Cool Gains
        self._kp_cool = kwargs.get("kp_cool")
        self._ki_cool = kwargs.get("ki_cool")
        self._kd_cool = kwargs.get("kd_cool")
        self._ke_cool = kwargs.get("ke_cool")

        pwm_cool = kwargs.get("pwm_cool")
        self._pwm_cool = pwm_cool.total_seconds() if pwm_cool is not None else None

        self._p = self._i = self._d = self._e = self._dt = 0
        self._control_output = self._pid_output = self._output_min
        self._force_on = False
        self._force_off = False
        self._boost_pid_off = kwargs["boost_pid_off"]
        self._overshoot_protection = kwargs["overshoot_protection"]

        self._autotune = str(kwargs["autotune"]).lower()
        if self._autotune not in [
            "ziegler-nichols",
            "tyreus-luyben",
            "ciancone-marlin",
            "pessen-integral",
            "some-overshoot",
            "no-overshoot",
            "brewing",
        ]:
            self._autotune = "none"

        self._noiseband = kwargs["noiseband"]
        self._cold_tolerance = abs(kwargs["cold_tolerance"])
        self._hot_tolerance = abs(kwargs["hot_tolerance"])
        self._last_sensor_update = time.time()
        self._last_ext_sensor_update = time.time()

        # Autotune creates the PID controller when it has found the gains.
        self._pid_controller = None
        if self._autotune != "none":
            self._pid_mode = "off"
            self._pid_autotune = pid_controller.PIDAutotune(
                self._difference,
                self._lookback,
                self._pid_out_min,
                self._pid_out_max,
                self._noiseband,
                time.time,
            )
            _LOGGER.warning(
                "%s: Autotune will run with the target temperature "
                "set after 10 temperature samples from sensor. Changes submitted "
                "after doesn't have any effect until autotuning is finished",
                self.unique_id,
            )
        else:
            _LOGGER.debug(
                "%s: PID Gains kp = %s, ki = %s, kd = %s",
                self.unique_id,
                self.kp,
                self.ki,
                self.kd,
            )
            self._pid_controller = pid_controller.PID(
                self.kp,
                self.ki,
                self.kd,
                self.ke,
                self._pid_out_min,
                self._pid_out_max,
                self._sampling_period.total_seconds(),
                self._derivative_filter_seconds,
                self._error_deadband,
                self._allow_negative_integral,
            )

    @property
    def kp(self) -> float:
        """Return active Kp depending on current HVAC mode."""
        return self._get_parameter("kp")

    @property
    def ki(self) -> float:
        """Return active Ki depending on current HVAC mode."""
        return self._get_parameter("ki")

    @property
    def kd(self) -> float:
        """Return active Kd depending on current HVAC mode."""
        return self._get_parameter("kd")

    @property
    def ke(self) -> float:
        """Return active Ke depending on current HVAC mode."""
        return self._get_parameter("ke")

    @property
    def pwm(self) -> float:
        """Return active PWM depending on current HVAC mode."""
        return self._get_parameter("pwm")

    @property
    def output_min(self) -> float:
        """Return the minimum output value."""
        return self._get_parameter("output_min")

    @property
    def output_max(self) -> float:
        """Return the maximum output value."""
        return self._get_parameter("output_max")

    async def async_added_to_hass(self):
        """Run when entity about to be added."""
        await super().async_added_to_hass()

        async def _async_startup(*_):
            """Init on startup once HA is fully loaded."""
            sensor_state = self.hass.states.get(self._sensor_entity_id)
            if sensor_state and sensor_state.state not in (
                STATE_UNKNOWN,
                STATE_UNAVAILABLE,
            ):
                self._async_update_temp(sensor_state)
            if self._ext_sensor_entity_id is not None:
                ext_sensor_state = self.hass.states.get(self._ext_sensor_entity_id)
                if ext_sensor_state and ext_sensor_state.state not in (
                    STATE_UNKNOWN,
                    STATE_UNAVAILABLE,
                ):
                    self._async_update_ext_temp(ext_sensor_state)

            # Only control heating once HA is ready
            await self._async_control_heating(calc_pid=True)

        # When HA is already running, the first control pass is deferred to the end of
        # this method so it uses the restored mode and set point. On a cold start the
        # EVENT_HOMEASSISTANT_STARTED callback does the same once hardware entities are ready.
        hass_running = self.hass.state == CoreState.running
        if not hass_running:
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _async_startup)

        # Add listeners
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._sensor_entity_id], self._async_sensor_changed
            )
        )
        self.async_on_remove(
            async_track_state_report_event(
                self.hass, [self._sensor_entity_id], self._async_sensor_changed
            )
        )
        if self._ext_sensor_entity_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    self._ext_sensor_entity_id,
                    self._async_ext_sensor_changed,
                )
            )
        if self._heater_entity_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, self._heater_entity_id, self._async_switch_changed
                )
            )
        if self._cooler_entity_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, self._cooler_entity_id, self._async_switch_changed
                )
            )
        if self._keep_alive:
            self.async_on_remove(
                async_track_time_interval(
                    self.hass, self._async_control_heating, self._keep_alive
                )
            )
        if self._sampling_period:
            self.async_on_remove(
                async_track_time_interval(
                    self.hass, self.calc_pid, self._sampling_period
                )
            )
        clamp_entities = set(
            [
                e
                for e in (
                    self._output_clamp_low,
                    self._output_clamp_high,
                    self._output_clamp_low_cool,
                    self._output_clamp_high_cool,
                )
                if isinstance(e, str) and cv.entity_id(e)
            ]
        )

        if clamp_entities:
            for entity_id in clamp_entities:
                state = self.hass.states.get(entity_id)
                if state is not None:
                    self._async_update_clamp_from_state(entity_id, state.state)

            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    clamp_entities,
                    self._async_output_clamp_changed,
                )
            )

        # Determine if entity is configured via YAML or UI (ConfigEntry)
        is_yaml_config = (
            not hasattr(self, "registry_entry")
            or self.registry_entry is None
            or self.registry_entry.config_entry_id is None
        )

        # Check If we have an old state
        old_state = await self.async_get_last_state()
        if old_state is not None:
            # If we have a previously saved temperature
            if old_state.attributes.get(ATTR_TEMPERATURE) is None:
                if self._target_temp is None:
                    if self._ac_mode:
                        self._target_temp = self.max_temp
                    else:
                        self._target_temp = self.min_temp
                _LOGGER.warning(
                    "%s: No setpoint available in old state, falling back to %s",
                    self.entity_id,
                    self._target_temp,
                )
            else:
                self._target_temp = float(
                    old_state.attributes.get(ATTR_TEMPERATURE, 20)
                )

            if is_yaml_config:
                for preset_mode in [
                    "away_temp",
                    "eco_temp",
                    "boost_temp",
                    "comfort_temp",
                    "home_temp",
                    "sleep_temp",
                    "activity_temp",
                ]:
                    if old_state.attributes.get(preset_mode) is not None:
                        setattr(
                            self,
                            f"_{preset_mode}",
                            float(old_state.attributes.get(preset_mode, 0)),
                        )
                        self._support_flags |= ClimateEntityFeature.PRESET_MODE

            if old_state.attributes.get(ATTR_PRESET_MODE) is not None:
                self._attr_preset_mode = old_state.attributes.get(ATTR_PRESET_MODE)
            if (
                isinstance(old_state.attributes.get("pid_i"), (float, int))
                and self._pid_controller is not None
            ):
                self._p, self._i, self._d = [
                    float(old_state.attributes.get(k, 0))
                    for k in ("pid_p", "pid_i", "pid_d")
                ]
                self._pid_controller._proportional = self._p
                self._pid_controller._integral = self._i
                self._pid_controller._derivative = self._d
                self._pid_output = self._p + self._i + self._d
            if old_state.state in [HVACMode.HEAT, HVACMode.COOL, HVACMode.OFF]:
                self._apply_hvac_mode_state(old_state.state)
            else:
                self._apply_hvac_mode_state(
                    self._hvac_mode
                    if self._hvac_mode
                    in [HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL, HVACMode.OFF]
                    else HVACMode.OFF
                )

            if is_yaml_config and self._pid_controller is not None:
                # Climate is configured via YAML, restore PID gains and mode from previous state

                def restore_pid_gains(gain_name: str, default_value: float) -> None:
                    """Restore PID gain from previous state or use default."""
                    if old_state.attributes.get(gain_name) is not None:
                        gain_value = float(
                            old_state.attributes.get(gain_name, default_value)
                        )
                        setattr(self, f"_{gain_name}", gain_value)

                for gain_name, default_value in [
                    ("kp", 100),
                    ("ki", 0),
                    ("kd", 0),
                    ("ke", 0),
                ]:
                    restore_pid_gains(gain_name, default_value)

                if any(
                    [
                        old_state.attributes.get("kp_cool") is not None,
                        old_state.attributes.get("ki_cool") is not None,
                        old_state.attributes.get("kd_cool") is not None,
                        old_state.attributes.get("ke_cool") is not None,
                    ]
                ):
                    for gain_name, default_value in [
                        ("kp_cool", None),
                        ("ki_cool", None),
                        ("kd_cool", None),
                        ("ke_cool", None),
                    ]:
                        restore_pid_gains(gain_name, default_value)

                self._pid_controller.set_pid_param(self.kp, self.ki, self.kd, self.ke)

            if str(old_state.attributes.get("pid_mode", "auto")).lower() in [
                "auto",
                "off",
            ]:
                self._pid_mode = str(
                    old_state.attributes.get("pid_mode", "auto")
                ).lower()

            # Restoration of last_switch_cycle_time
            restored_cycle_time = old_state.attributes.get("last_switch_cycle_time")
            restored_switch_state = old_state.attributes.get("last_switch_state")
            if restored_cycle_time is not None:
                try:
                    dt_str = str(restored_cycle_time)
                    restored_posix = datetime.fromisoformat(dt_str).timestamp()
                    elapsed = time.time() - restored_posix
                    if elapsed >= 0:
                        self._last_switch_cycle_timestamp = restored_posix
                        self._last_switch_cycle_time = time.monotonic() - elapsed
                        if isinstance(restored_switch_state, bool):
                            self._last_switch_state = restored_switch_state
                except (ValueError, TypeError) as ex:
                    _LOGGER.warning(
                        "%s: Could not restore last_switch_cycle_time from %s: %s",
                        self.entity_id,
                        restored_cycle_time,
                        ex,
                    )

        else:
            # No previous state, try and restore defaults
            if self._target_temp is None:
                if self._ac_mode:
                    self._target_temp = self.max_temp
                else:
                    self._target_temp = self.min_temp
            _LOGGER.warning(
                "%s: No setpoint to restore, setting to %s",
                self.entity_id,
                self._target_temp,
            )

            self._apply_hvac_mode_state(
                self._hvac_mode
                if self._hvac_mode
                in [HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL, HVACMode.OFF]
                else HVACMode.OFF
            )

        # Restore does not go through async_set_hvac_mode, so record the active mode here.
        if self._hvac_mode != HVACMode.OFF:
            self._last_active_hvac = self._hvac_mode

        # Start controlling once the previous state is restored, so the first control pass
        # uses the restored mode and set point and only drives the device once.
        if hass_running:
            await _async_startup()

    @property
    def should_poll(self):
        """Return the polling state."""
        return False

    @property
    def name(self):
        """Return the name of the thermostat."""
        return self._name

    @property
    def unique_id(self):
        """Return a unique ID."""
        return self._unique_id

    @staticmethod
    def _get_number_entity_domain(entity_id):
        entity_domain = split_entity_id(entity_id)[0]
        return (
            INPUT_NUMBER_DOMAIN
            if entity_domain == INPUT_NUMBER_DOMAIN
            else NUMBER_DOMAIN
        )

    @property
    def precision(self):
        """Return the precision of the system."""
        if self._temp_precision is not None:
            return self._temp_precision
        return super().precision

    @property
    def target_temperature_step(self):
        """Return the supported step of target temperature."""
        return self._target_temperature_step

    @property
    def native_temperature_unit(self):
        """Return the unit of measurement."""
        return self._unit

    @property
    def native_current_temperature(self):
        """Return the sensor temperature."""
        return self._current_temp

    @property
    def native_target_temperature(self):
        """Return the temperature we try to reach."""
        return self._target_temp

    if not _HAS_NATIVE_TEMPERATURE_PROPERTIES:
        # Point the legacy attributes to the native ones on older Home Assistant.
        temperature_unit = native_temperature_unit
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature

    @property
    def hvac_mode(self):
        """Return current operation."""
        return self._hvac_mode

    @property
    def hvac_action(self):
        """Return the current running hvac operation if supported.
        Need to be one of CURRENT_HVAC_*.
        """
        if self._hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if not self._is_device_active:
            return HVACAction.IDLE
        if self._hvac_mode == HVACMode.COOL:
            return HVACAction.COOLING
        return HVACAction.HEATING

    @property
    def preset_mode(self):
        """Return the current preset mode, e.g., home, away, temp."""
        return self._attr_preset_mode

    @property
    def preset_modes(self):
        """Return a list of available preset modes."""
        preset_modes = [PRESET_NONE]
        for mode, preset_mode_temp in self._preset_modes_temp.items():
            if preset_mode_temp is not None:
                preset_modes.append(mode)
        return preset_modes

    @property
    def _preset_modes_temp(self):
        """Return a list of preset modes and their temperatures"""
        return {
            PRESET_AWAY: self._away_temp,
            PRESET_ECO: self._eco_temp,
            PRESET_BOOST: self._boost_temp,
            PRESET_COMFORT: self._comfort_temp,
            PRESET_HOME: self._home_temp,
            PRESET_SLEEP: self._sleep_temp,
            PRESET_ACTIVITY: self._activity_temp,
        }

    @property
    def _preset_temp_modes(self):
        """Return a list of preset temperature and their modes"""
        return {
            self._away_temp: PRESET_AWAY,
            self._eco_temp: PRESET_ECO,
            self._boost_temp: PRESET_BOOST,
            self._comfort_temp: PRESET_COMFORT,
            self._home_temp: PRESET_HOME,
            self._sleep_temp: PRESET_SLEEP,
            self._activity_temp: PRESET_ACTIVITY,
        }

    @property
    def presets(self):
        """Return a dict of available preset and temperatures."""
        presets = {}
        for mode, preset_mode_temp in self._preset_modes_temp.items():
            if preset_mode_temp is not None:
                presets.update({mode: preset_mode_temp})
        return presets

    def _get_parameter(self, name):
        pid_mode = "_pid_off" if self.pid_mode == "off" else "_pid_on"
        cool = "_cool" if self._hvac_mode == HVACMode.COOL else ""
        for param_name in [
            f"_{name}{pid_mode}{cool}",
            f"_{name}_pid_on{cool}",
            f"_{name}{cool}",
            f"_{name}{pid_mode}",
            f"_{name}_pid_on",
            f"_{name}",
        ]:
            if hasattr(self, param_name) and getattr(self, param_name) is not None:
                return getattr(self, param_name)
        return

    @property
    def min_on_cycle_duration(self):
        name = "min_on_cycle_duration"
        value = self._get_parameter(name)
        if value is None:
            raise ValueError(f"Parameter {name} is not defined for this thermostat.")
        return value

    @property
    def min_off_cycle_duration(self):
        name = "min_off_cycle_duration"
        value = self._get_parameter(name)
        if value is None:
            return self._get_parameter("min_on_cycle_duration")
        return value

    @property
    def pid_parm(self):
        """Return the pid parameters of the thermostat."""
        return self.kp, self.ki, self.kd

    @property
    def pid_control_p(self):
        """Return the proportional output of PID controller."""
        return self._p

    @property
    def pid_control_i(self):
        """Return the integral output of PID controller."""
        return self._i

    @property
    def pid_control_d(self):
        """Return the derivative output of PID controller."""
        return self._d

    @property
    def pid_control_e(self):
        """Return the external output of external temperature compensation."""
        return self._e

    @property
    def pid_mode(self):
        """Return the PID operating mode."""
        return self._pid_mode

    @property
    def pid_control_output(self):
        """Return the pid control output of the thermostat."""
        return self._control_output

    @property
    def output_clamp_low(self):
        """Return the low clamp value for PID output."""
        if self._hvac_mode == HVACMode.COOL:
            if isinstance(self._output_clamp_low_cool, str):
                return self.__clamp_low_value_cool__
            if self._output_clamp_low_cool is not None:
                return self._output_clamp_low_cool

        if isinstance(self._output_clamp_low, str):
            return self.__clamp_low_value__
        return self._output_clamp_low

    @property
    def output_clamp_high(self):
        """Return the high clamp value for PID output."""
        if self._hvac_mode == HVACMode.COOL:
            if isinstance(self._output_clamp_high_cool, str):
                return self.__clamp_high_value_cool__
            if self._output_clamp_high_cool is not None:
                return self._output_clamp_high_cool

        if isinstance(self._output_clamp_high, str):
            return self.__clamp_high_value__
        return self._output_clamp_high

    @property
    def extra_state_attributes(self):
        """attributes to include in entity"""
        device_state_attributes = {
            "away_temp": self._away_temp,
            "eco_temp": self._eco_temp,
            "boost_temp": self._boost_temp,
            "comfort_temp": self._comfort_temp,
            "home_temp": self._home_temp,
            "sleep_temp": self._sleep_temp,
            "activity_temp": self._activity_temp,
            "control_output": self._control_output,
            "kp": self._kp,
            "ki": self._ki,
            "kd": self._kd,
            "ke": self._ke,
            "pid_mode": self.pid_mode,
            "pid_i": 0 if self._autotune != "none" else self.pid_control_i,
            "derivative_filter": self._derivative_filter_seconds,
            "last_switch_cycle_time": (
                datetime.fromtimestamp(self._last_switch_cycle_timestamp).isoformat()
                if self._last_switch_cycle_timestamp is not None
                else None
            ),
            "last_switch_state": self._last_switch_state,
        }
        if any([self._kp_cool, self._ki_cool, self._kd_cool, self._ke_cool]):
            device_state_attributes.update(
                {
                    "kp_cool": self._kp_cool,
                    "ki_cool": self._ki_cool,
                    "kd_cool": self._kd_cool,
                    "ke_cool": self._ke_cool,
                }
            )
        if self._debug:
            device_state_attributes.update(
                {
                    "pid_p": 0 if self._autotune != "none" else self.pid_control_p,
                    "pid_d": 0 if self._autotune != "none" else self.pid_control_d,
                    "pid_e": 0 if self._autotune != "none" else self.pid_control_e,
                    "pid_dt": 0 if self._autotune != "none" else self._dt,
                }
            )

        if self._autotune != "none":
            device_state_attributes.update(
                {
                    "autotune_status": self._pid_autotune.state,
                    "autotune_sample_time": self._pid_autotune.sample_time,
                    "autotune_tuning_rule": self._autotune,
                    "autotune_set_point": self._pid_autotune.set_point,
                    "autotune_peak_count": self._pid_autotune.peak_count,
                    "autotune_buffer_full": round(self._pid_autotune.buffer_full, 2),
                    "autotune_buffer_length": self._pid_autotune.buffer_length,
                }
            )
        return device_state_attributes

    @callback
    def _async_update_clamp_from_state(self, entity_id: str, state_value: str) -> None:
        """Update clamp internal values from entity state."""
        if state_value in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            _LOGGER.warning(
                "%s: Output clamp entity %s is unavailable or unknown",
                self.entity_id,
                entity_id,
            )
            return

        try:
            new_value = float(state_value)
        except ValueError:
            _LOGGER.error(
                "%s: Invalid output clamp value from entity %s: %s",
                self.entity_id,
                entity_id,
                state_value,
            )
            return

        if entity_id == self._output_clamp_low:
            if isinstance(self._output_clamp_high, str):
                high_clamp = self.__clamp_high_value__
            else:
                high_clamp = self._output_clamp_high
            self.__clamp_low_value__ = min(
                max(new_value, self._output_min), 0.9 * high_clamp
            )
            _LOGGER.debug(
                "%s: Output clamp low set to %s from entity %s",
                self.entity_id,
                self.__clamp_low_value__,
                entity_id,
            )
        if entity_id == self._output_clamp_high:
            if isinstance(self._output_clamp_low, str):
                low_clamp = self.__clamp_low_value__
            else:
                low_clamp = self._output_clamp_low
            self.__clamp_high_value__ = min(
                max(new_value, 1.1 * low_clamp), self._output_max
            )
            _LOGGER.debug(
                "%s: Output clamp high set to %s from entity %s",
                self.entity_id,
                self.__clamp_high_value__,
                entity_id,
            )
        if entity_id == self._output_clamp_low_cool:
            if isinstance(self._output_clamp_high_cool, str):
                high_clamp = abs(self.__clamp_high_value_cool__)
            else:
                high_clamp = abs(self._output_clamp_high_cool)
            self.__clamp_low_value_cool__ = min(
                max(new_value, abs(self._output_min_cool)), 0.9 * high_clamp
            )
            _LOGGER.debug(
                "%s: Output clamp low (cool) set to %s from entity %s",
                self.entity_id,
                self.__clamp_low_value_cool__,
                entity_id,
            )
        if entity_id == self._output_clamp_high_cool:
            if isinstance(self._output_clamp_low_cool, str):
                low_clamp = abs(self.__clamp_low_value_cool__)
            else:
                low_clamp = abs(self._output_clamp_low_cool)
            self.__clamp_high_value_cool__ = min(
                max(new_value, 1.1 * low_clamp), abs(self._output_max_cool)
            )
            _LOGGER.debug(
                "%s: Output clamp high (cool) set to %s from entity %s",
                self.entity_id,
                self.__clamp_high_value_cool__,
                entity_id,
            )

    @callback
    def _async_output_clamp_changed(self, event: Event[EventStateChangedData]) -> None:
        """Handle output clamp entity state changes."""
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        if new_state is None:
            return

        self._async_update_clamp_from_state(entity_id, new_state.state)

        # Schedule reapplying the PID limits and controlling the heating
        self.hass.async_create_task(self._async_apply_clamp_change())

    async def _async_apply_clamp_change(self) -> None:
        """Reapply PID limits and update heating control when clamp values change."""
        await self.async_set_hvac_mode(
            self._hvac_mode
            if self._hvac_mode in [HVACMode.HEAT_COOL, HVACMode.HEAT, HVACMode.COOL]
            else HVACMode.OFF
        )
        await self._async_control_heating()

    def _apply_hvac_mode_state(self, hvac_mode: HVACMode | str) -> bool:
        """Apply the HVAC mode and the output limits it defines, without driving the device."""
        if hvac_mode == HVACMode.HEAT:
            self._hvac_mode = HVACMode.HEAT
            self._pid_out_min = self.output_min
            self._pid_out_max = self.output_max
            self._pid_clamp_low = self.output_clamp_low
            self._pid_clamp_high = self.output_clamp_high
            self._difference = self.output_max - self.output_min
        elif hvac_mode == HVACMode.COOL:
            self._hvac_mode = HVACMode.COOL
            self._pid_out_min = -abs(self.output_max)
            self._pid_out_max = -abs(self.output_min)
            self._pid_clamp_low = -abs(self.output_clamp_high)
            self._pid_clamp_high = -abs(self.output_clamp_low)
            self._difference = abs(self.output_max - self.output_min)
        elif hvac_mode == HVACMode.HEAT_COOL:
            self._hvac_mode = HVACMode.HEAT_COOL
            self._pid_out_min = -self.output_max
            self._pid_out_max = self.output_max
            self._pid_clamp_low = -self.output_clamp_high
            self._pid_clamp_high = self.output_clamp_high
            self._difference = 2 * abs(self._output_max)
        elif hvac_mode == HVACMode.OFF:
            self._hvac_mode = HVACMode.OFF
            self._control_output = 0
            self._pid_out_min = self._pid_out_max = self._pid_clamp_low = (
                self._pid_clamp_high
            ) = 0
        else:
            _LOGGER.error("%s: Unrecognized HVAC mode: %s", self.entity_id, hvac_mode)
            return False

        if self._pid_controller:
            self._pid_controller.set_pid_param(self.kp, self.ki, self.kd, self.ke)
            self._pid_controller.out_min = self._pid_clamp_low
            self._pid_controller.out_max = self._pid_clamp_high
        return True

    async def async_set_hvac_mode(self, hvac_mode: HVACMode | str) -> None:
        """Set new target hvac mode."""
        if not self._apply_hvac_mode_state(hvac_mode):
            return

        if hvac_mode == HVACMode.OFF:
            self._control_output = 0
            # Clear the samples to avoid integrating the off period
            self._previous_temp = None
            self._previous_temp_time = None
            self._last_pid_calc_time = None
            if self._pid_controller is not None:
                self._pid_controller.clear_samples(clear_integral=False)
            await self.set_control_value()

        if self._hvac_mode != HVACMode.OFF:
            # Reset integral and force turn off previous devices if the active thermal direction changed
            if (
                self._last_active_hvac is not None
                and self._last_active_hvac != self._hvac_mode
            ):
                # Turn off all physical entities immediately before starting the new mode
                all_on_off, all_analog = self._separate_entities_by_control_type(
                    self._all_heat_cool_entities
                )
                if all_on_off:
                    await self._async_device_turn_off(all_on_off, force=True)
                if all_analog:
                    await self._async_set_analog_value(all_analog, 0.0)

                # Reset cycle timers to allow immediate action in the new mode
                self._last_switch_state = None
                self._last_switch_cycle_time = None
                self._last_analog_state = None
                self._last_analog_cycle_time = None

                # Reset PID samples and integral
                if self._pid_controller is not None:
                    self._previous_temp = None
                    self._previous_temp_time = None
                    self._last_pid_calc_time = None
                    self._pid_controller.clear_samples(clear_integral=True)

            self._last_active_hvac = self._hvac_mode
            await self._async_control_heating(calc_pid=True)

        # Ensure we update the current operation after changing the mode
        self.async_write_ha_state()

    async def _async_close_previous_period(self) -> None:
        """Close the previous time period before a setpoint change to avoid integral kick."""
        if self._current_temp is None or self._target_temp is None:
            return

        # 1. We advance the clock to the present moment to settle the entirety of the previous setpoint.
        if not self._sampling_period:
            now = time.time()
            self._previous_temp_time = self._cur_temp_time
            self._cur_temp_time = now

        # 2. We force the PID calculation on the previous setpoint
        await self._async_control_heating(calc_pid=True)

        # 3. We equalize the timestamps so that the immediate calculation with the new setpoint gives dt = 0
        if not self._sampling_period:
            self._previous_temp_time = self._cur_temp_time

    async def async_set_temperature(self, **kwargs):
        """Set new target temperature."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return

        if temperature != self._target_temp:
            # Close out the previous period before modifying flags or setpoint
            await self._async_close_previous_period()

            if self._current_temp is not None and temperature > self._current_temp:
                self._force_on = True
            elif self._current_temp is not None and temperature < self._current_temp:
                self._force_off = True

            if (
                temperature in self._preset_temp_modes
                and self._preset_sync_mode == "sync"
            ):
                await self.async_set_preset_mode(self._preset_temp_modes[temperature])
            else:
                await self.async_set_preset_mode(PRESET_NONE)
                self._target_temp = temperature

        await self._async_control_heating(calc_pid=True)
        self.async_write_ha_state()

    async def async_set_pid(self, **kwargs):
        """Set PID parameters."""
        # Update the PID parameters if provided in kwargs
        for param in (
            "kp",
            "ki",
            "kd",
            "ke",
            "kp_cool",
            "ki_cool",
            "kd_cool",
            "ke_cool",
        ):
            if kwargs.get(param) is not None:
                setattr(self, f"_{param}", float(kwargs[param]))

        # Apply the new PID parameters to the controller
        if self._pid_controller is not None:
            self._pid_controller.set_pid_param(self.kp, self.ki, self.kd, self.ke)

        # Save new PID parameters to the config entry if available
        config_entry_id = (
            getattr(self.registry_entry, "config_entry_id", None)
            if hasattr(self, "registry_entry") and self.registry_entry is not None
            else None
        )

        if config_entry_id:
            config_entry = self.hass.config_entries.async_get_entry(config_entry_id)
            if config_entry:
                new_options = dict(config_entry.options)
                for param in (
                    "kp",
                    "ki",
                    "kd",
                    "ke",
                    "kp_cool",
                    "ki_cool",
                    "kd_cool",
                    "ke_cool",
                ):
                    if (
                        hasattr(self, f"_{param}")
                        and getattr(self, f"_{param}") is not None
                    ):
                        new_options[param] = getattr(self, f"_{param}")

                # Update the config entry with the new PID parameters
                self.hass.config_entries.async_update_entry(
                    config_entry, options=new_options
                )

        await self._async_control_heating(calc_pid=True)
        self.async_write_ha_state()

    async def async_set_pid_mode(self, **kwargs):
        """Set PID parameters."""
        mode = kwargs.get("mode", None)
        assert mode is not None, "PID mode must be specified"
        assert str(mode).upper() in ["AUTO", "OFF"], (
            "PID mode must be either 'AUTO' or 'OFF'"
        )
        if str(mode).upper() in ["AUTO", "OFF"] and self._pid_controller is not None:
            self._pid_mode = str(mode).lower()
        await self._async_control_heating(calc_pid=True)

    async def async_set_preset_temp(self, **kwargs):
        """Set the presets modes temperatures."""
        # Save new preset temperatures to the config entry if available
        config_entry_id = (
            getattr(self.registry_entry, "config_entry_id", None)
            if hasattr(self, "registry_entry") and self.registry_entry is not None
            else None
        )
        config_entry = None
        new_options = {}
        if config_entry_id:
            config_entry = self.hass.config_entries.async_get_entry(config_entry_id)
            new_options = dict(config_entry.options) if config_entry else {}

        for preset_name, preset_temp in kwargs.items():
            if "disable" in preset_name and not preset_temp:
                continue
            value = (
                None
                if "disable" in preset_name
                else (max(min(float(preset_temp), self.max_temp), self.min_temp))
            )
            setattr(self, f"_{preset_name.replace('_disable', '')}", value)
            if config_entry:
                new_options[preset_name.replace("_disable", "")] = value

        if config_entry:
            # Update the config entry with the new preset temperatures
            self.hass.config_entries.async_update_entry(
                config_entry, options=new_options
            )

        if self.presets:
            self._support_flags |= ClimateEntityFeature.PRESET_MODE
        else:
            self._support_flags &= ~ClimateEntityFeature.PRESET_MODE

        await self._async_control_heating(calc_pid=True)

    async def async_set_derivative_filter(self, **kwargs):
        """Set derivative filter time constant."""
        derivative_filter = kwargs.get("derivative_filter")
        if derivative_filter is not None:
            if isinstance(derivative_filter, timedelta):
                self._derivative_filter = derivative_filter
                self._derivative_filter_seconds = derivative_filter.total_seconds()
            else:
                self._derivative_filter_seconds = float(derivative_filter)
                self._derivative_filter = timedelta(
                    seconds=int(self._derivative_filter_seconds)
                )

            if self._pid_controller is not None:
                self._pid_controller.derivative_filter = self._derivative_filter_seconds
            await self._async_control_heating(calc_pid=True)
            self.async_write_ha_state()

    async def clear_integral(self, **kwargs):
        """Clear the integral value."""
        value = float(kwargs.get("value", 0.0))
        if self._pid_controller is not None:
            self._pid_controller.integral = value
            self._i = self._pid_controller.integral
            self.async_write_ha_state()

    @property
    def min_temp(self):
        """Return the minimum temperature."""
        if self._min_temp:
            return self._min_temp

        # get default temp from super class
        return super().min_temp

    @property
    def max_temp(self):
        """Return the maximum temperature."""
        if self._max_temp:
            return self._max_temp

        # Get default temp from super class
        return super().max_temp

    @staticmethod
    def _extract_state_timestamp(state: Any) -> float:
        """Extract the best available timestamp from a state object."""
        return getattr(
            state,
            "last_reported_timestamp",
            getattr(
                state,
                "last_updated_timestamp",
                getattr(state, "last_changed_timestamp", time.time()),
            ),
        )

    @callback
    def _async_sensor_changed(self, event: Event) -> None:
        """Handle temperature sensor state or report updates."""
        new_state = event.data.get("new_state")
        if new_state is None or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return

        # 1. Extract event timestamp for deduplication and timing computations
        event_time = self._extract_state_timestamp(new_state)

        # Deduplicate calls in case both state_changed and state_report listeners handle the exact same event
        if self._cur_temp_time == event_time and self._previous_temp is not None:
            return

        self._previous_temp_time = self._cur_temp_time
        self._cur_temp_time = event_time

        # 2. Update temperature readings
        self._async_update_temp(new_state)
        self._trigger_source = "sensor"

        # 3. Schedule heating control pass
        _LOGGER.debug(
            "%s: Received updated temperature: %s",
            self.entity_id,
            self._current_temp,
        )
        if self.hass is not None:
            self.hass.async_create_task(
                self._async_control_heating(calc_pid=True),
                eager_start=True,
            )
            self.async_write_ha_state()

    @callback
    def _async_ext_sensor_changed(self, event: Event) -> None:
        """Handle external temperature sensor state changes."""
        new_state = event.data.get("new_state")
        if new_state is None or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return

        self._async_update_ext_temp(new_state)
        self._trigger_source = "ext_sensor"
        _LOGGER.debug(
            "%s: Received new external temperature: %s", self.entity_id, self._ext_temp
        )
        if self.hass is not None:
            self.hass.async_create_task(
                self._async_control_heating(calc_pid=False), eager_start=True
            )

    @callback
    def _async_switch_changed(self, event: Event) -> None:
        """Handle heater switch state changes."""
        new_state = event.data.get("new_state")
        if new_state is None:
            _LOGGER.debug(
                "%s: Switch %s event received, new state is None, ignoring.",
                self.entity_id,
                event.event_type,
            )
            return
        _LOGGER.debug(
            "%s: Switch %s event received, writing state to DB.",
            self.entity_id,
            event.event_type,
        )
        if event.data.get("entity_id") in self._all_heat_cool_entities:
            active = self._is_device_active
            if (
                self._last_switch_state is not None
                and active != self._last_switch_state
            ):
                # The device was switched by another actor: restart the cycle timer from now.
                self._mark_switch_state(active)
        if self.hass is not None:
            self.async_write_ha_state()

    @callback
    def _async_update_temp(self, state) -> None:
        """Update thermostat with latest state from sensor."""
        try:
            self._previous_temp = self._current_temp
            self._current_temp = float(state.state)
            self._last_sensor_update = self._extract_state_timestamp(state)
        except ValueError as ex:
            _LOGGER.debug(
                "%s: Unable to update from sensor %s: %s",
                self.entity_id,
                self._sensor_entity_id,
                ex,
            )

    @callback
    def _async_update_ext_temp(self, state) -> None:
        """Update thermostat with latest state from external sensor."""
        try:
            self._ext_temp = float(state.state)
            self._last_ext_sensor_update = self._extract_state_timestamp(state)
        except ValueError as ex:
            _LOGGER.debug(
                "%s: Unable to update from sensor %s: %s",
                self.entity_id,
                self._ext_sensor_entity_id,
                ex,
            )

    async def _async_control_heating(
        self, now: datetime | None = None, calc_pid: bool = False
    ) -> None:
        """Run PID controller, optional autotune for faster integration"""
        if self.hass.state != CoreState.running:
            # Only control heating once HA is ready: sensor events received during
            # startup would drive the device with incomplete inputs.
            return
        async with self._temp_lock:
            if not self._active and None not in (self._current_temp, self._target_temp):
                self._active = True
                _LOGGER.info(
                    "%s: Obtained temperature %s with set point %s. Activating Smart"
                    "Thermostat.",
                    self.entity_id,
                    self._current_temp,
                    self._target_temp,
                )

            if (
                self._sensor_stall != 0
                and time.time() - self._last_sensor_update > self._sensor_stall
            ):
                # sensor not updated for too long, considered as stall, set to safety level
                _LOGGER.warning(
                    "%s: Sensor %s has not updated for %.1f seconds. Setting output to safety level (%.1f).",
                    self.entity_id,
                    self._sensor_entity_id,
                    time.time() - self._last_sensor_update,
                    self._output_safety,
                )
                self._control_output = self._output_safety

            elif not self._active or self._hvac_mode == HVACMode.OFF:
                if (
                    self._force_off_state
                    and self._hvac_mode == HVACMode.OFF
                    and self._is_device_active
                ):
                    _LOGGER.warning(
                        "%s: %s is active while HVAC mode is 'OFF'. Turning OFF.",
                        self.entity_id,
                        ", ".join(self._all_heat_cool_entities),
                    )
                    self._control_output = 0

            elif self.pid_mode == "off":
                # Hysteresis control
                if self._hvac_mode == HVACMode.COOL:
                    if self._current_temp >= self._target_temp + self._hot_tolerance:
                        self._control_output = self._pid_out_min
                    elif self._current_temp <= self._target_temp - self._cold_tolerance:
                        self._control_output = self._pid_out_max
                else:
                    # En mode HEAT : ON si T <= target - cold_tolerance, OFF si T >= target + hot_tolerance
                    if self._current_temp <= self._target_temp - self._cold_tolerance:
                        self._control_output = self._pid_out_max
                    elif self._current_temp >= self._target_temp + self._hot_tolerance:
                        self._control_output = self._pid_out_min

            else:
                # Refresh external compensation (feedforward) in case outdoor sensor updated without calc_pid
                if self._ext_temp is not None and self._target_temp is not None:
                    self._e = round(
                        self.ke * (self._target_temp - self._ext_temp),
                        self._output_precision,
                    )
                else:
                    self._e = 0.0

                if calc_pid and self._sampling_period.total_seconds() == 0:
                    await self.calc_pid()

                # Round value to configured precision to avoid excessive updates for small changes
                self._control_output = round(
                    self._pid_output + self._e, self._output_precision
                )
                if not self._output_precision:
                    self._control_output = int(self._control_output)
                self._control_output = max(
                    min(self._control_output, self._pid_clamp_high), self._pid_clamp_low
                )

            if self._hvac_mode != HVACMode.OFF or self._force_off_state:
                await self.set_control_value()
            self.async_write_ha_state()

    @property
    def _is_device_available(self) -> bool:
        for entity in self._controlled_entities:
            state = self.hass.states.get(entity)
            if state is None or state.state in [STATE_UNAVAILABLE, STATE_UNKNOWN]:
                return False
        return True

    def _is_entity_available(self, entity_id: str) -> bool:
        """Check if a given entity is available."""
        state = self.hass.states.get(entity_id)
        return state is not None and state.state not in [
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ]

    @property
    def _is_device_active(self):
        """If any of the devices is currently active."""
        on_off_entities, analog_entities = self._separate_entities_by_control_type(
            self._all_heat_cool_entities
        )

        active = False
        if on_off_entities:
            expected = [STATE_ON, ValveState.OPEN, ValveState.OPENING]
            if self._heater_polarity_invert:
                expected = [STATE_OFF, ValveState.CLOSED, ValveState.CLOSING]
            for entity in on_off_entities:
                state_obj = self.hass.states.get(entity)
                if state_obj is None or state_obj.state in (
                    STATE_UNAVAILABLE,
                    STATE_UNKNOWN,
                ):
                    continue
                if split_entity_id(entity)[0] == CLIMATE_DOMAIN:
                    is_on = state_obj.state not in (HVACMode.OFF, STATE_OFF)
                    if self._heater_polarity_invert:
                        is_on = not is_on
                    if is_on:
                        active = True
                        break
                elif state_obj.state in expected:
                    active = True
                    break
        if analog_entities:
            # Case for non-toggleable / analog devices
            for entity in analog_entities:
                state_obj = self.hass.states.get(entity)
                if state_obj is None or state_obj.state in (
                    STATE_UNAVAILABLE,
                    STATE_UNKNOWN,
                ):
                    continue

                state = state_obj.state
                entity_domain = split_entity_id(entity)[0]

                if entity_domain == CLIMATE_DOMAIN:
                    attrs = state_obj.attributes
                    hvac_modes = attrs.get(ATTR_HVAC_MODES, [])
                    if HVACMode.OFF in hvac_modes:
                        if state != HVACMode.OFF:
                            active = True
                            break
                    else:
                        # Heat/cool-only climate entity without HVACMode.OFF:
                        # consider it inactive once its target temperature is at its off fallback.
                        hvac_action = attrs.get("hvac_action")
                        if hvac_action in (HVACAction.HEATING, HVACAction.COOLING):
                            active = True
                            break
                        current_target = attrs.get(ATTR_TEMPERATURE)
                        device_min_temp = attrs.get(ATTR_MIN_TEMP)
                        device_max_temp = attrs.get(ATTR_MAX_TEMP)
                        if current_target is not None:
                            if (
                                self._ac_mode
                                and not self._heater_entity_id
                                and device_max_temp is not None
                            ):
                                off_target = float(device_max_temp)
                                if float(current_target) < off_target:
                                    active = True
                                    break
                            elif device_min_temp is not None:
                                off_target = max(
                                    self._output_min, float(device_min_temp)
                                )
                                if device_max_temp is not None:
                                    off_target = min(off_target, float(device_max_temp))
                                if float(current_target) > off_target:
                                    active = True
                                    break
                    continue

                # Try numeric conversion (e.g. position %, brightness, input_number value)
                try:
                    if float(state) > 0:
                        active = True
                        break
                except ValueError:
                    # Fallback for non-numeric state representations
                    if state in (STATE_ON, ValveState.OPEN, ValveState.OPENING):
                        active = True
                        break
        return active

    @property
    def supported_features(self):
        """Return the list of supported features."""
        return self._support_flags

    @property
    def _controlled_entities(self) -> list[str]:
        """Return the entity or entities to be controlled based on HVAC mode."""
        entities_list: list[str] = []

        if self.hvac_mode == HVACMode.COOL and self._cooler_entity_id:
            entities = self._cooler_entity_id
            entities_list = entities if isinstance(entities, list) else [entities]
        elif self.hvac_mode == HVACMode.HEAT and self._heater_entity_id:
            entities = self._heater_entity_id
            entities_list = entities if isinstance(entities, list) else [entities]
        else:  # Case for OFF or unhandled modes
            entities_list = self._all_heat_cool_entities

        return [entity for entity in entities_list if entity is not None]

    @property
    def _all_heat_cool_entities(self) -> list[str]:
        """Return all heater and cooler entities. Useful for HVACMode.OFF or unhandled modes."""
        entities_list: list[str] = []
        for target in (self._heater_entity_id, self._cooler_entity_id):
            if target:
                if isinstance(target, list):
                    entities_list.extend(target)
                else:
                    entities_list.append(target)
        return [entity for entity in entities_list if entity is not None]

    def _is_entity_analog(self, entity_id: str) -> bool:
        """Check if the given entity supports analog control (e.g., set_position) or is digital (on/off)."""
        if self._force_pwm_mode:
            return False

        domain = split_entity_id(entity_id)[0]
        analog = False
        if domain == VALVE_DOMAIN:
            state = self.hass.states.get(entity_id)
            supported_features = (
                state.attributes.get("supported_features", 0) if state else 0
            )
            analog = bool(supported_features & ValveEntityFeature.SET_POSITION)
        elif domain == LIGHT_DOMAIN:
            state = self.hass.states.get(entity_id)
            color_modes = (
                state.attributes.get(ATTR_SUPPORTED_COLOR_MODES) if state else None
            )
            analog = brightness_supported(color_modes)
        elif domain == FAN_DOMAIN:
            state = self.hass.states.get(entity_id)
            supported_features = (
                state.attributes.get("supported_features", 0) if state else 0
            )
            analog = bool(supported_features & FanEntityFeature.SET_SPEED)
        elif domain == CLIMATE_DOMAIN:
            analog = True  # Climate entities are considered analog since they can be set to specific temperatures
        else:
            # For other domains, we can check if they have a 'set_value' service or similar to determine if they are analog
            services = self.hass.services.async_services().get(domain, {})
            analog = any(
                service_name in services
                for service_name in ["set_value", "set_position", "set_brightness"]
            )
        return analog

    def _separate_entities_by_control_type(
        self, entities: list[str]
    ) -> tuple[list[str], list[str]]:
        """Separate the given entities into analog and on/off control types."""
        analog_entities = []
        on_off_entities = []
        for entity in entities:
            if self._is_entity_analog(entity):
                analog_entities.append(entity)
            else:
                on_off_entities.append(entity)
        return on_off_entities, analog_entities

    def _device_service(self, entity_id: str, active: bool) -> tuple[str, str]:
        """Return the (domain, service) tuple turning the given entity ON or OFF."""
        domain = split_entity_id(entity_id)[0]
        effective_active = not active if self._heater_polarity_invert else active
        if domain == VALVE_DOMAIN:
            service = SERVICE_OPEN_VALVE if effective_active else SERVICE_CLOSE_VALVE
        else:
            service = SERVICE_TURN_ON if effective_active else SERVICE_TURN_OFF

        # If domain (i.e GROUP domain) has no turn_on/turn_off service, then fallback to homeassistant domain
        if domain != VALVE_DOMAIN and not self.hass.services.has_service(
            domain, service
        ):
            domain = "homeassistant"

        return domain, service

    def _min_switch_cycle_allows(self, active: bool) -> bool:
        """Return True when the device stayed long enough in its current state."""
        if self._last_switch_cycle_time is None:
            return True
        if not active and self._hvac_mode == HVACMode.OFF:
            return True
        duration = self.min_off_cycle_duration if active else self.min_on_cycle_duration
        # Check if overshooting target while control output is 0
        is_overshooting = (
            self._hvac_mode == HVACMode.HEAT and self._current_temp > self._target_temp
        ) or (
            self._hvac_mode == HVACMode.COOL and self._current_temp < self._target_temp
        )

        # Check control output is minimal
        is_output_zero = abs(self._control_output) <= self._output_min

        # Bypass min on cycle duration if overshooting while PID says we shouldn't heat/cool
        if (
            not active
            and self._overshoot_protection
            and is_overshooting
            and is_output_zero
        ):
            _LOGGER.debug(
                "%s: Overshoot protection active (T=%.2f, SP=%.2f), bypassing min ON cycle",
                self.entity_id,
                self._current_temp,
                self._target_temp,
            )
            return True
        return (
            time.monotonic() - self._last_switch_cycle_time >= duration.total_seconds()
        )

    def _min_analog_cycle_allows(self, active: bool) -> bool:
        """Return True when the analog device stayed long enough in its current active/inactive state."""
        if self._last_analog_cycle_time is None:
            return True
        if not active and self._hvac_mode == HVACMode.OFF:
            return True
        duration = self.min_off_cycle_duration if active else self.min_on_cycle_duration

        # Check if overshooting target while control output is 0
        is_overshooting = (
            self._hvac_mode == HVACMode.HEAT and self._current_temp > self._target_temp
        ) or (
            self._hvac_mode == HVACMode.COOL and self._current_temp < self._target_temp
        )

        # Check control output is minimal
        is_output_zero = abs(self._control_output) <= self._output_min

        # Bypass min on cycle duration if overshooting while PID says we shouldn't heat/cool
        if (
            not active
            and self._overshoot_protection
            and is_overshooting
            and is_output_zero
        ):
            _LOGGER.debug(
                "%s: Overshoot protection active (T=%.2f, SP=%.2f), bypassing min ON cycle (analog)",
                self.entity_id,
                self._current_temp,
                self._target_temp,
            )
            return True

        return (
            time.monotonic() - self._last_analog_cycle_time >= duration.total_seconds()
        )

    def _mark_switch_state(self, active: bool) -> None:
        """Remember the last known state of the switch devices and when it changed."""
        self._last_switch_state = active
        self._last_switch_cycle_time = time.monotonic()
        self._last_switch_cycle_timestamp = time.time()  # Absolute POSIX timestamp

    def _mark_analog_state(self, active: bool) -> None:
        """Remember the last known state of the analog devices and when it changed."""
        self._last_analog_state = active
        self._last_analog_cycle_time = time.monotonic()

    async def _async_set_device_state(
        self, entities: list[str], active: bool, force: bool = False
    ) -> None:
        state = "ON" if active else "OFF"

        if not self._is_device_available:
            _LOGGER.warning(
                "%s: Device is not ready, 'Turn %s' rejected for %s",
                self.entity_id,
                state,
                ", ".join(entities),
            )
            return

        refresh = self._last_switch_state == active
        if not refresh and self._last_switch_state is None:
            # Nothing was requested yet: re-sending the state the device already has is
            # a refresh.
            refresh = self._is_device_active == active

        if (
            not refresh
            and not force
            and self._last_switch_state is not None
            and not self._min_switch_cycle_allows(active)
        ):
            _LOGGER.debug(
                "%s: Reject request turning %s %s: Cycle is too short",
                self.entity_id,
                state,
                ", ".join(entities),
            )
            return

        if refresh:
            _LOGGER.debug(
                "%s: Refresh state %s %s", self.entity_id, state, ", ".join(entities)
            )
            # Au démarrage (_last_device_state is None), si l'appareil est déjà dans l'état
            # demandé (refresh), on mémorise son état SANS démarrer de timer de cycle (_last_heat_cycle_time resta None)
            # pour permettre un basculement immédiat si la première mesure de température l'exige.
            if self._last_switch_state is None:
                self._last_switch_state = active
                return
        else:
            _LOGGER.debug(
                "%s: Turning %s %s", self.entity_id, state, ", ".join(entities)
            )

        for entity in entities:
            domain, service = self._device_service(entity, active)
            _LOGGER.debug(
                "%s: Calling %s.%s on %s", self.entity_id, domain, service, entity
            )
            await self.hass.services.async_call(
                domain, service, {ATTR_ENTITY_ID: entity}
            )

        # Dès qu'une transition effective a lieu (refresh is False), on enregistre l'état ET le timestamp !
        if not refresh:
            self._mark_switch_state(active)

    async def _async_device_turn_on(self, entities: list[str] | None = None):
        """Turn the toggleable devices on."""
        if not entities:
            entities, _ = self._separate_entities_by_control_type(
                self._controlled_entities
            )
        await self._async_set_device_state(entities, True)

    async def _async_device_turn_off(
        self, entities: list[str] | None = None, force: bool = False
    ):
        """Turn the toggleable devices off."""
        if not entities:
            entities, _ = self._separate_entities_by_control_type(
                self._controlled_entities
            )
        await self._async_set_device_state(entities, False, force=force)

    async def _async_set_analog_value(self, entities: list[str], value: float):
        """Set the analog value for the given entities while respecting an isolated cycle timer."""
        target_active = value > 0

        # Only enforce the cycle timer if there is a state transition (0 <-> >0)
        first_turn_on = self._last_analog_state is None
        state_transition = first_turn_on or (target_active != self._last_analog_state)
        if (
            not first_turn_on
            and state_transition
            and not self._min_analog_cycle_allows(target_active)
        ):
            _LOGGER.debug(
                "%s: Reject analog state change to %s for %s: Analog cycle is too short",
                self.entity_id,
                value,
                ", ".join(entities),
            )
            return

        # Store initial state if it's the first time we are setting an analog value
        if self._last_analog_state is None:
            self._last_analog_state = target_active

        # Check Output Deadband threshold for analog variations
        if (
            not state_transition
            and self._output_deadband > 0.0
            and self._last_sent_analog_value is not None
        ):
            delta = abs(value - self._last_sent_analog_value)
            # Allow mandatory limits (0% shutoff and 100% full open) to bypass deadband
            if delta < self._output_deadband and value not in (
                self._output_min,
                self._output_max,
            ):
                _LOGGER.debug(
                    "%s: Reject analog change to %.2f (delta %.2f < deadband %.2f) for %s",
                    self.entity_id,
                    value,
                    delta,
                    self._output_deadband,
                    ", ".join(entities),
                )
                return

        _LOGGER.debug(
            "%s: Change state of %s to %s",
            self.entity_id,
            ", ".join(entities),
            value,
        )

        for entity_id in entities:
            if not self._is_entity_available(entity_id):
                _LOGGER.warning(
                    "%s: Device is not ready, 'Set analog value' rejected for %s",
                    self.entity_id,
                    entity_id,
                )
                continue

            entity_domain = split_entity_id(entity_id)[0]
            if entity_domain == LIGHT_DOMAIN:
                data = {
                    ATTR_ENTITY_ID: entity_id,
                    ATTR_BRIGHTNESS_PCT: round(value),
                }
                await self.hass.services.async_call(
                    LIGHT_DOMAIN, SERVICE_TURN_LIGHT_ON, data
                )
            elif entity_domain == VALVE_DOMAIN:
                data = {ATTR_ENTITY_ID: entity_id, ATTR_POSITION: round(value)}
                await self.hass.services.async_call(
                    VALVE_DOMAIN, SERVICE_SET_VALVE_POSITION, data
                )
            elif entity_domain == FAN_DOMAIN:
                data = {ATTR_ENTITY_ID: entity_id, ATTR_PERCENTAGE: round(value)}
                await self.hass.services.async_call(
                    FAN_DOMAIN, SERVICE_TURN_FAN_ON, data
                )
            elif entity_domain == CLIMATE_DOMAIN:
                state_obj = self.hass.states.get(entity_id)
                state = state_obj.state if state_obj else None
                attrs = state_obj.attributes if state_obj else {}
                hvac_modes = attrs.get(ATTR_HVAC_MODES, [])
                device_min_temp = attrs.get(ATTR_MIN_TEMP)
                device_max_temp = attrs.get(ATTR_MAX_TEMP)

                if self.hvac_mode == HVACMode.OFF:
                    if HVACMode.OFF in hvac_modes:
                        if state != HVACMode.OFF:
                            await self.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_HVAC_MODE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_HVAC_MODE: HVACMode.OFF,
                                },
                            )
                    else:
                        fallback_temp = None
                        if (
                            self._ac_mode
                            and not self._heater_entity_id
                            and device_max_temp is not None
                        ):
                            fallback_temp = float(device_max_temp)
                        elif device_min_temp is not None:
                            fallback_temp = max(
                                self._output_min, float(device_min_temp)
                            )
                            if device_max_temp is not None:
                                fallback_temp = min(
                                    fallback_temp, float(device_max_temp)
                                )
                        current_target = attrs.get(ATTR_TEMPERATURE)
                        if (
                            fallback_temp is not None
                            and current_target != fallback_temp
                        ):
                            await self.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_TEMPERATURE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_TEMPERATURE: fallback_temp,
                                },
                            )
                else:
                    if self.hvac_mode != state and self.hvac_mode in hvac_modes:
                        await self.hass.services.async_call(
                            CLIMATE_DOMAIN,
                            SERVICE_SET_HVAC_MODE,
                            {
                                ATTR_ENTITY_ID: entity_id,
                                ATTR_HVAC_MODE: self.hvac_mode,
                            },
                        )

                    clamped_value = value
                    if device_min_temp is not None:
                        clamped_value = max(clamped_value, float(device_min_temp))
                    if device_max_temp is not None:
                        clamped_value = min(clamped_value, float(device_max_temp))

                    default_step = (
                        PRECISION_WHOLE
                        if self.hass.config.units.temperature_unit
                        == UnitOfTemperature.FAHRENHEIT
                        else PRECISION_HALVES
                    )

                    raw_step = attrs.get(ATTR_TARGET_TEMP_STEP)
                    target_step = (
                        float(raw_step) if raw_step and raw_step > 0 else default_step
                    )
                    target_temp = round(
                        round(clamped_value / target_step) * target_step, 2
                    )
                    current_target = attrs.get(ATTR_TEMPERATURE)

                    if current_target is None or abs(
                        clamped_value - current_target
                    ) >= (target_step - 1e-4):
                        if target_temp != current_target:
                            await self.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_TEMPERATURE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_TEMPERATURE: target_temp,
                                },
                            )
            else:
                data = {
                    ATTR_ENTITY_ID: entity_id,
                    ATTR_VALUE: round(value, self._output_precision),
                }
                await self.hass.services.async_call(
                    self._get_number_entity_domain(entity_id),
                    SERVICE_SET_VALUE,
                    data,
                )

        # If a real transition 0 <-> >0 has occurred, we update the cycle timer
        self._last_sent_analog_value = value
        if state_transition:
            self._mark_analog_state(target_active)

    async def async_set_preset_mode(self, preset_mode: str):
        """Set new preset mode.
        This method must be run in the event loop and returns a coroutine.
        """
        if preset_mode not in self.preset_modes:
            return
        if preset_mode == PRESET_NONE and self.preset_mode == PRESET_NONE:
            return

        # Closing the previous period before switching to a new preset (and thus a new _target_temp)
        await self._async_close_previous_period()

        if preset_mode != PRESET_NONE and self.preset_mode == PRESET_NONE:
            self._saved_target_temp = self._target_temp
            self._target_temp = self.presets[preset_mode]
        elif preset_mode == PRESET_NONE and self.preset_mode != PRESET_NONE:
            self._target_temp = self._saved_target_temp
        else:
            self._target_temp = self.presets[preset_mode]

        self._attr_preset_mode = preset_mode

        if self._boost_pid_off and self._attr_preset_mode == PRESET_BOOST:
            # Force PID OFF if requested and boost mode is active
            await self.async_set_pid_mode(mode="off")
        elif self._boost_pid_off and self._attr_preset_mode != PRESET_BOOST:
            # Force PID Auto if managed by boost_pid_off and not in boost mode
            await self.async_set_pid_mode(mode="auto")
        else:
            # if boost_pid_off is false, don't change the PID mode
            await self._async_control_heating(calc_pid=True)
        self.async_write_ha_state()

    @property
    def _outdoor_reading_missing(self) -> bool:
        """Return True when an outdoor sensor is configured but has no value yet."""
        return self._ext_sensor_entity_id is not None and self._ext_temp is None

    async def calc_pid(self, time_func: object = None):
        """calculate control output and handle autotune"""
        if (
            self._hvac_mode == HVACMode.OFF
            or self._current_temp is None
            or self._target_temp is None
        ):
            return
        if self._autotune != "none":
            if self._trigger_source == "sensor":
                self._trigger_source = None
                finished = self._pid_autotune.run(self._current_temp, self._target_temp)
                if (
                    finished
                    and self._pid_autotune.state
                    == pid_controller.PIDAutotune.STATE_FAILED
                ):
                    # There are no gains to apply. The next sample starts a new run.
                    _LOGGER.warning(
                        "%s: Autotune failed, no stable oscillation after %s peaks. "
                        "Starting again",
                        self.entity_id,
                        self._pid_autotune.peak_count,
                    )
                elif finished:
                    for tuning_rule in self._pid_autotune.tuning_rules:
                        params = self._pid_autotune.get_pid_parameters(tuning_rule)
                        _LOGGER.warning(
                            "%s: Now running PID Autotuner with rule %s"
                            ": Kp=%s, Ki=%s, Kd=%s",
                            self.entity_id,
                            tuning_rule,
                            params.Kp,
                            params.Ki,
                            params.Kd,
                        )
                    params = self._pid_autotune.get_pid_parameters(self._autotune)
                    suffix = "_cool" if self._hvac_mode == HVACMode.COOL else ""
                    setattr(self, f"_kp{suffix}", params.Kp)
                    setattr(self, f"_ki{suffix}", params.Ki)
                    setattr(self, f"_kd{suffix}", params.Kd)
                    _LOGGER.warning(
                        "%s: Now running on PID Controller using "
                        "rule %s: Kp=%s, Ki=%s, Kd=%s",
                        self.entity_id,
                        self._autotune,
                        self.kp,
                        self.ki,
                        self.kd,
                    )
                    self._pid_controller = pid_controller.PID(
                        self.kp,
                        self.ki,
                        self.kd,
                        self.ke,
                        self._pid_out_min,
                        self._pid_out_max,
                        self._sampling_period.total_seconds(),
                        self._derivative_filter_seconds,
                        self._error_deadband,
                        self._allow_negative_integral,
                    )
                    self._autotune = "none"
            self._pid_output = self._pid_autotune.output
            self._p = self._i = self._d = error = self._dt = 0
        else:
            if self.pid_mode == "off":
                return
            update = False
            external = None if self._outdoor_reading_missing else self._e
            if self._previous_temp_time is None:
                self._previous_temp_time = time.time()
            if self._cur_temp_time is None:
                self._cur_temp_time = time.time()
            self._previous_temp_time = min(
                self._previous_temp_time, self._cur_temp_time
            )
            if self._sampling_period:
                # Fixed-rate mode: dt is the wall-clock time between two PID computations
                now = time.time()
                last = self._last_pid_calc_time
                self._last_pid_calc_time = now
                self._pid_output, update = self._pid_controller.calc(
                    self._current_temp,
                    self._target_temp,
                    now,
                    last,
                    external=external,
                )
            else:
                self._pid_output, update = self._pid_controller.calc(
                    self._current_temp,
                    self._target_temp,
                    self._cur_temp_time,
                    self._previous_temp_time,
                    external=external,
                )
            self._p = round(self._pid_controller.proportional, self._output_precision)
            self._i = round(self._pid_controller.integral, self._output_precision)
            self._d = round(self._pid_controller.derivative, self._output_precision)
            self._pid_output = round(self._pid_output, self._output_precision)
            if not self._output_precision:
                self._pid_output = int(self._pid_output)
            error = self._pid_controller.error
            self._dt = self._pid_controller.dt
            if update:
                _LOGGER.debug(
                    "%s: New PID output: %s (error = %.2f, dt = %.2f, "
                    "p=%.2f, i=%.2f, d=%.2f, e=%.2f)",
                    self.entity_id,
                    str(self._pid_output),
                    error,
                    self._dt,
                    self._p,
                    self._i,
                    self._d,
                    self._e,
                )

    async def set_control_value(self):
        """Set Output value for heater"""
        control_entities = (
            self._controlled_entities
            if self._control_output != 0
            else self._all_heat_cool_entities
        )
        on_off_entities, analog_entities = self._separate_entities_by_control_type(
            control_entities
        )

        if on_off_entities:
            if abs(self._control_output) == self._difference:
                if not self._is_device_active:
                    _LOGGER.debug(
                        "%s: Output is %s. Request turning ON %s",
                        self.entity_id,
                        self._difference,
                        ", ".join(on_off_entities),
                    )
                await self._async_device_turn_on(on_off_entities)
            elif abs(self._control_output) > 0:
                await self.pwm_switch(on_off_entities)
            else:
                if self._is_device_active:
                    _LOGGER.debug(
                        "%s: Output is 0. Request turning OFF %s",
                        self.entity_id,
                        ", ".join(on_off_entities),
                    )
                await self._async_device_turn_off(on_off_entities)
        if analog_entities:
            if self._control_output != 0 or self._is_device_active:
                await self._async_set_analog_value(
                    analog_entities, abs(self._control_output)
                )

    async def pwm_switch(self, entities: list[str]):
        """turn off and on the heater proportionally to control_value."""
        time_passed = (
            float("inf")
            if self._last_switch_cycle_time is None
            else time.monotonic() - self._last_switch_cycle_time
        )
        # Compute time_on based on active PWM duration and PID output
        active_pwm = self.pwm
        time_on = active_pwm * abs(self._control_output) / self._difference
        time_off = active_pwm - time_on
        # Check time_on and time_off are not too short
        if 0 < time_on < self.min_on_cycle_duration.total_seconds():
            # time_on is too short, increase time_off and time_on
            time_off *= self.min_on_cycle_duration.total_seconds() / time_on
            time_on = self.min_on_cycle_duration.total_seconds()
        if 0 < time_off < self.min_off_cycle_duration.total_seconds():
            # time_off is too short, increase time_on and time_off
            time_on *= self.min_off_cycle_duration.total_seconds() / time_off
            time_off = self.min_off_cycle_duration.total_seconds()
        if self._is_device_active:
            if time_on <= time_passed or self._force_off:
                _LOGGER.debug(
                    "%s: ON time passed. Request turning OFF %s",
                    self.entity_id,
                    ", ".join(entities),
                )
                await self._async_device_turn_off(entities)
            else:
                _LOGGER.debug(
                    "%s: Time until %s turns OFF: %s sec",
                    self.entity_id,
                    ", ".join(entities),
                    int(time_on - time_passed),
                )
                if self._keep_alive:
                    await self._async_device_turn_on(entities)
        else:
            if time_off <= time_passed or self._force_on:
                _LOGGER.debug(
                    "%s: OFF time passed. Request turning ON %s",
                    self.entity_id,
                    ", ".join(entities),
                )
                await self._async_device_turn_on(entities)
            else:
                _LOGGER.debug(
                    "%s: Time until %s turns ON: %s sec",
                    self.entity_id,
                    ", ".join(entities),
                    int(time_off - time_passed),
                )
                if self._keep_alive:
                    await self._async_device_turn_off(entities)
        self._force_on = False
        self._force_off = False
