"""Tests for the startup guard on control passes (Z-Wave error 219)."""

import time
from datetime import datetime, timedelta

import pytest
from homeassistant.components.climate import (
    ATTR_TEMPERATURE,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
)
from homeassistant.const import (
    SERVICE_TURN_OFF as SWITCH_TURN_OFF,
)
from homeassistant.const import (
    SERVICE_TURN_ON as SWITCH_TURN_ON,
)
from homeassistant.core import CoreState, State
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_mock_service,
    mock_restore_cache,
)

from custom_components.smart_thermostat.const import DOMAIN


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def _config():
    return {
        CLIMATE_DOMAIN: {
            "platform": DOMAIN,
            "name": "Test Thermostat",
            "heater": "switch.heater_switch",
            "target_sensor": "sensor.temperature",
            "outdoor_sensor": "sensor.outdoor_temperature",
            "target_temp": 21.0,
            "pwm": timedelta(minutes=15),
            "sampling_period": timedelta(seconds=250),
            "keep_alive": timedelta(seconds=500),
            "ke": 0.7,
            "kp": 0.0,
            "ki": 0.0,
            "kd": 0.0,
        }
    }


def _restore(hass):
    mock_restore_cache(
        hass,
        (
            State(
                "climate.test_thermostat",
                HVACMode.HEAT,
                attributes={ATTR_TEMPERATURE: 21.0, "pid_i": 0.0},
            ),
        ),
    )


def _entity(hass):
    return hass.data["entity_components"]["climate"].get_entity(
        "climate.test_thermostat"
    )


async def _prepare(hass, outdoor: str | None = None):
    calls = async_mock_service(hass, "switch", "turn_on")
    calls += async_mock_service(hass, "switch", "turn_off")
    _restore(hass)
    hass.states.async_set("sensor.temperature", "18.0")
    if outdoor is not None:
        hass.states.async_set("sensor.outdoor_temperature", outdoor)
    hass.states.async_set("switch.heater_switch", "off")
    return calls


async def test_sensor_events_during_startup_do_not_command_heater(hass):
    """Sensor events received before HA is ready must not drive the heater."""
    calls = await _prepare(hass)
    hass.set_state(CoreState.starting)

    assert await async_setup_component(hass, CLIMATE_DOMAIN, _config())
    await hass.async_block_till_done()

    hass.states.async_set("sensor.outdoor_temperature", "unknown")
    await hass.async_block_till_done()
    assert _entity(hass)._ext_temp is None, "unknown outdoor value must be ignored"
    assert calls == []

    hass.states.async_set("sensor.temperature", "18.1")
    await hass.async_block_till_done()
    assert calls == []

    hass.states.async_set("sensor.outdoor_temperature", "8.4")
    await hass.async_block_till_done()
    assert calls == []


async def test_startup_issues_single_heater_command(hass):
    """After the start event, one command matches the computed PWM state."""
    calls = await _prepare(hass)
    hass.set_state(CoreState.starting)

    assert await async_setup_component(hass, CLIMATE_DOMAIN, _config())
    await hass.async_block_till_done()

    hass.states.async_set("sensor.temperature", "18.1")
    hass.states.async_set("sensor.outdoor_temperature", "8.4")
    await hass.async_block_till_done()
    assert calls == []

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert [call.service for call in calls] == ["turn_on"]
    state = hass.states.get("climate.test_thermostat")
    assert state.attributes["control_output"] == 8.8


async def test_control_runs_when_ha_is_already_running(hass):
    """A reload while HA is running still controls the heater immediately."""
    calls = await _prepare(hass, outdoor="8.4")

    assert await async_setup_component(hass, CLIMATE_DOMAIN, _config())
    await hass.async_block_till_done()

    assert calls
    assert calls[0].service == "turn_on"
    assert (
        hass.states.get("climate.test_thermostat").attributes["control_output"] == 8.8
    )


async def test_startup_restoration_with_ke_and_sampling_period(hass):
    """Verify PID output is correctly restored on startup when sampling_period and Ke are active."""
    # 1. Mock restored state from previous HA session (I = -18.7, P = 0, D = 0)
    old_state = State(
        "climate.boiler_thermostat",
        HVACMode.HEAT,
        {
            ATTR_TEMPERATURE: 17.0,
            "pid_p": 0.0,
            "pid_i": -18.7,
            "pid_d": 0.0,
            "pid_mode": "auto",
        },
    )

    mock_restore_cache(hass, [old_state])

    # 2. Setup mock config entry with options dictionary
    hass.states.async_set("switch.boiler_heat_demand", STATE_OFF)
    config_data = {
        "name": "Boiler thermostat",
        "heater": "switch.boiler_heat_demand",
        "target_sensor": "sensor.reference_temperature",
        "outdoor_sensor": "sensor.outdoor_temperature",
        "kp": 50.0,
        "ki": 0.0035,
        "kd": 0.0,
        "ke": 1.2,
        "keep_alive": {"seconds": 60},
        "sampling_period": {"seconds": 60},
        "sensor_stall": {"hours": 6},
        "pwm": {"minutes": 30},
        "min_cycle_duration": {"minutes": 3},
        "min_off_cycle_duration": {"minutes": 10},
    }

    entry = MockConfigEntry(
        domain="smart_thermostat",
        data=config_data,
        options=config_data,
    )
    entry.add_to_hass(hass)
    async_mock_service(hass, SWITCH_DOMAIN, SWITCH_TURN_ON)
    async_mock_service(hass, SWITCH_DOMAIN, SWITCH_TURN_OFF)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # 3. Inject temperature states matching the issue condition
    hass.states.async_set("sensor.reference_temperature", "17.0")
    hass.states.async_set("sensor.outdoor_temperature", "1.4")
    await hass.async_block_till_done()

    # Trigger HA start event to run initial control pass
    hass.bus.async_fire("homeassistant_started")
    await hass.async_block_till_done()

    # 4. Assertions
    climate_state = hass.states.get("climate.boiler_thermostat")
    assert climate_state is not None

    # pid_output (-18.7) + Ke (18.72) = 0.02 -> rounded to 0.0%
    assert climate_state.attributes.get("control_output") == 0.0
    assert climate_state.attributes.get("pid_i") == -18.7

    # Ensure heater switch was NOT turned on at startup
    heater_state = hass.states.get("switch.boiler_heat_demand")
    assert heater_state is not None
    assert heater_state.state == STATE_OFF


async def test_startup_restoration_of_last_switch_cycle_time(hass):
    """Verify last_switch_cycle_time is correctly restored and monotonic time reconstructed on startup."""
    # 1. Mock switch services to prevent ServiceNotFound during the initial control pass
    async_mock_service(hass, SWITCH_DOMAIN, SWITCH_TURN_ON)
    async_mock_service(hass, SWITCH_DOMAIN, SWITCH_TURN_OFF)

    # 2. Simulate a restored state saved 120 seconds ago (ISO timestamp)
    now_posix = time.time()
    past_posix = now_posix - 120.0
    past_iso_str = datetime.fromtimestamp(past_posix).isoformat()

    old_state = State(
        "climate.boiler_thermostat",
        HVACMode.HEAT,
        {
            ATTR_TEMPERATURE: 20.0,
            "pid_mode": "auto",
            "last_switch_cycle_time": past_iso_str,
        },
    )

    mock_restore_cache(hass, [old_state])

    # 3. Mock entity states matching setpoint to prevent immediate state trigger on startup
    hass.states.async_set("switch.boiler_heat_demand", STATE_OFF)
    hass.states.async_set("sensor.reference_temperature", "20.0")

    config_data = {
        "name": "Boiler thermostat",
        "heater": "switch.boiler_heat_demand",
        "target_sensor": "sensor.reference_temperature",
        "kp": 100.0,
        "ki": 0.0,
        "kd": 0.0,
        "min_cycle_duration": {"minutes": 5},
    }

    entry = MockConfigEntry(
        domain="smart_thermostat",
        data=config_data,
        options=config_data,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # 4. Retrieve the thermostat entity instance from the climate component
    component = hass.data["climate"]
    thermostat = component.get_entity("climate.boiler_thermostat")
    assert thermostat is not None

    # 5. Assertions
    # The restored POSIX timestamp matches the past state timestamp (within sub-microsecond float precision)
    assert thermostat._last_switch_cycle_timestamp == pytest.approx(past_posix)

    # The reconstructed monotonic delta correctly reflects elapsed wall-clock time (~120s)
    current_monotonic = time.monotonic()
    elapsed_monotonic = current_monotonic - thermostat._last_switch_cycle_time
    assert abs(elapsed_monotonic - 120.0) < 1.0

    # The extra_state_attributes dictionary exposes the restored ISO string
    climate_state = hass.states.get("climate.boiler_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("last_switch_cycle_time") == past_iso_str


async def test_restored_negative_integral_survives_missing_outdoor_reading(hass):
    """A restored negative integral must not be clamped while the outdoor value is unknown."""
    async_mock_service(hass, "switch", "turn_on")
    async_mock_service(hass, "switch", "turn_off")
    mock_restore_cache(
        hass,
        (
            State(
                "climate.test_thermostat",
                HVACMode.HEAT,
                attributes={ATTR_TEMPERATURE: 21.0, "pid_i": -5.0},
            ),
        ),
    )
    hass.states.async_set("sensor.temperature", "21.0")
    hass.states.async_set("sensor.outdoor_temperature", "unavailable")
    hass.states.async_set("switch.heater_switch", "off")
    config = _config()
    config[CLIMATE_DOMAIN]["sampling_period"] = timedelta(seconds=0)
    config[CLIMATE_DOMAIN]["kp"] = 10.0
    config[CLIMATE_DOMAIN]["ki"] = 0.001

    assert await async_setup_component(hass, CLIMATE_DOMAIN, config)
    await hass.async_block_till_done()
    hass.states.async_set("sensor.temperature", "21.0", {"updated": 1})
    await hass.async_block_till_done()

    assert _entity(hass)._ext_temp is None
    assert hass.states.get("climate.test_thermostat").attributes["pid_i"] == -5.0

    hass.states.async_set("sensor.outdoor_temperature", "10.0")
    await hass.async_block_till_done()
    hass.states.async_set("sensor.temperature", "21.0", {"updated": 2})
    await hass.async_block_till_done()

    state = hass.states.get("climate.test_thermostat")
    assert state.attributes["pid_i"] == -5.0
    assert state.attributes["control_output"] == 2.7
