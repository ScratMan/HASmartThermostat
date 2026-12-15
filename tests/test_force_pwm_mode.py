"""Tests for force_pwm_mode parameter."""

import pytest
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.components.light import (
    ATTR_SUPPORTED_COLOR_MODES,
    ColorMode,
)
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.valve import (
    ATTR_CURRENT_POSITION,
    SERVICE_CLOSE_VALVE,
    SERVICE_OPEN_VALVE,
    ValveEntityFeature,
    ValveState,
)
from homeassistant.components.valve import DOMAIN as VALVE_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    CONF_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import async_mock_service

from custom_components.smart_thermostat import const
from custom_components.smart_thermostat.climate import DOMAIN


class MockSubClimate(ClimateEntity):
    """Minimal mock climate entity registered in HA entity component."""

    _attr_name = "Sub Thermostat"
    _attr_unique_id = "sub_thermostat"
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_hvac_mode = HVACMode.OFF
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self) -> None:
        self.turn_on_count = 0
        self.turn_off_count = 0

    async def async_turn_on(self) -> None:
        self.turn_on_count += 1
        self._attr_hvac_mode = HVACMode.HEAT
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        self.turn_off_count += 1
        self._attr_hvac_mode = HVACMode.OFF
        self.async_write_ha_state()


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_force_pwm_mode_climate_entity(hass: HomeAssistant):
    """Test that force_pwm_mode forces a climate entity into ON/OFF PWM mode."""
    sensor_id = "sensor.room_temp"
    hass.states.async_set(sensor_id, "18.0")

    sub_climate = MockSubClimate()
    sub_climate.entity_id = "climate.sub_thermostat"

    config = {
        "climate": {
            "platform": DOMAIN,
            CONF_NAME: "Test Force PWM Climate",
            const.CONF_HEATER: sub_climate.entity_id,
            const.CONF_SENSOR: sensor_id,
            const.CONF_TARGET_TEMP: 20.0,
            const.CONF_KP: 50.0,
            const.CONF_KI: 0.0,
            const.CONF_KD: 0.0,
            const.CONF_PWM: {"minutes": 10},
            const.CONF_KEEP_ALIVE: {"minutes": 1},
            const.CONF_FORCE_PWM_MODE: True,
            const.CONF_INITIAL_HVAC_MODE: HVACMode.HEAT,
        }
    }

    assert await async_setup_component(hass, CLIMATE_DOMAIN, config)
    await hass.data["entity_components"][CLIMATE_DOMAIN].async_add_entities(
        [sub_climate]
    )
    await hass.async_block_till_done()

    thermostat_entity = hass.data["entity_components"][CLIMATE_DOMAIN].get_entity(
        "climate.test_force_pwm_climate"
    )

    # Trigger control update now that sub_climate is registered
    hass.states.async_set(sensor_id, "18.5")
    await hass.async_block_till_done()

    # Error = +1.5°C -> Kp=50 -> output = 75% -> climate.turn_on must have been called
    assert sub_climate.turn_on_count >= 1
    assert sub_climate.hvac_mode == HVACMode.HEAT
    assert thermostat_entity._is_device_active is True

    # Raise room temperature above setpoint -> output = 0% -> climate.turn_off must be called
    hass.states.async_set(sensor_id, "22.0")
    await hass.async_block_till_done()

    assert sub_climate.turn_off_count >= 1
    assert sub_climate.hvac_mode == HVACMode.OFF
    assert thermostat_entity._is_device_active is False


@pytest.mark.asyncio
async def test_force_pwm_mode_dimmable_light_inverted(hass: HomeAssistant):
    """Test dimmable light (pilot wire / electrothermal actuator) with force_pwm_mode and invert_heater."""
    sensor_id = "sensor.room_temp"
    heater_id = "light.pilot_wire_dimmer"
    hass.states.async_set(sensor_id, "18.0")
    hass.states.async_set(
        heater_id,
        STATE_ON,
        {ATTR_SUPPORTED_COLOR_MODES: [ColorMode.BRIGHTNESS]},
    )

    turn_on_calls = async_mock_service(hass, LIGHT_DOMAIN, SERVICE_TURN_ON)
    turn_off_calls = async_mock_service(hass, LIGHT_DOMAIN, SERVICE_TURN_OFF)

    config = {
        "climate": {
            "platform": DOMAIN,
            CONF_NAME: "Test Force PWM Light Inverted",
            const.CONF_HEATER: heater_id,
            const.CONF_SENSOR: sensor_id,
            const.CONF_TARGET_TEMP: 20.0,
            const.CONF_KP: 50.0,
            const.CONF_KI: 0.0,
            const.CONF_KD: 0.0,
            const.CONF_PWM: {"minutes": 10},
            const.CONF_KEEP_ALIVE: {"minutes": 1},
            const.CONF_FORCE_PWM_MODE: True,
            const.CONF_INVERT_HEATER: True,
            const.CONF_INITIAL_HVAC_MODE: HVACMode.HEAT,
        }
    }

    assert await async_setup_component(hass, CLIMATE_DOMAIN, config)
    await hass.async_block_till_done()

    # Heating demand = 100% with invert_heater=True -> light.turn_off must be called (no brightness payload)
    assert len(turn_off_calls) >= 1
    assert turn_off_calls[-1].data == {ATTR_ENTITY_ID: heater_id}

    hass.states.async_set(heater_id, STATE_OFF)
    thermostat_entity = hass.data["entity_components"][CLIMATE_DOMAIN].get_entity(
        "climate.test_force_pwm_light_inverted"
    )
    assert thermostat_entity._is_device_active is True

    # Setpoint reached -> output = 0% with invert_heater=True -> light.turn_on must be called
    hass.states.async_set(sensor_id, "22.0")
    await hass.async_block_till_done()

    assert len(turn_on_calls) >= 1
    assert turn_on_calls[-1].data == {ATTR_ENTITY_ID: heater_id}


@pytest.mark.asyncio
async def test_force_pwm_mode_proportional_valve_inverted(hass: HomeAssistant):
    """Test proportional valve forced into PWM mode with invert_heater polarity."""
    sensor_id = "sensor.room_temp"
    heater_id = "valve.proportional_radiator"
    hass.states.async_set(sensor_id, "18.0")
    hass.states.async_set(
        heater_id,
        ValveState.OPEN,
        {
            ATTR_SUPPORTED_FEATURES: ValveEntityFeature.SET_POSITION,
            ATTR_CURRENT_POSITION: 100,
        },
    )

    open_calls = async_mock_service(hass, VALVE_DOMAIN, SERVICE_OPEN_VALVE)
    close_calls = async_mock_service(hass, VALVE_DOMAIN, SERVICE_CLOSE_VALVE)

    config = {
        "climate": {
            "platform": DOMAIN,
            CONF_NAME: "Test Force PWM Valve Inverted",
            const.CONF_HEATER: heater_id,
            const.CONF_SENSOR: sensor_id,
            const.CONF_TARGET_TEMP: 20.0,
            const.CONF_KP: 50.0,
            const.CONF_KI: 0.0,
            const.CONF_KD: 0.0,
            const.CONF_PWM: {"minutes": 10},
            const.CONF_KEEP_ALIVE: {"minutes": 1},
            const.CONF_FORCE_PWM_MODE: True,
            const.CONF_INVERT_HEATER: True,
            const.CONF_INITIAL_HVAC_MODE: HVACMode.HEAT,
        }
    }

    assert await async_setup_component(hass, CLIMATE_DOMAIN, config)
    await hass.async_block_till_done()

    # Heating demand = 100% + invert_heater=True -> valve.close_valve must be called
    assert len(close_calls) >= 1
    assert close_calls[-1].data[ATTR_ENTITY_ID] == heater_id

    hass.states.async_set(heater_id, ValveState.CLOSED)
    thermostat_entity = hass.data["entity_components"][CLIMATE_DOMAIN].get_entity(
        "climate.test_force_pwm_valve_inverted"
    )
    assert thermostat_entity._is_device_active is True

    # Setpoint reached -> output = 0% + invert_heater=True -> valve.open_valve must be called
    hass.states.async_set(sensor_id, "22.0")
    await hass.async_block_till_done()

    assert len(open_calls) >= 1
    assert open_calls[-1].data[ATTR_ENTITY_ID] == heater_id
