"""Tests for the PID autotune mode."""

import math

import pytest

from custom_components.smart_thermostat.pid_controller import PIDAutotune
from tests.test_min_cycle import (
    _entity,
    _restore,
    _setup_services,
    _start,
    _thermostat_config,
)


async def _run_autotune(entity, temperature, samples=2000):
    """Feed one temperature sample every 30 s until autotune ends, in any way."""
    autotune = entity._pid_autotune
    now = 0.0
    autotune._time = lambda: now
    for sample in range(samples):
        now += 30.0
        entity._current_temp = temperature(sample)
        entity._trigger_source = "sensor"
        await entity.calc_pid()
        if autotune.state in (PIDAutotune.STATE_SUCCEEDED, PIDAutotune.STATE_FAILED):
            return
    raise AssertionError("autotune did not end")


async def _start_autotune(hass, restore=True):
    await _setup_services(hass, follow_state=True)
    if restore:
        _restore(hass)
    await _start(
        hass,
        config=_thermostat_config(
            autotune="ziegler-nichols", noiseband=0.1, lookback="00:05:00"
        ),
    )
    return _entity(hass)


@pytest.mark.parametrize("restore", [True, False])
async def test_autotune_starts(hass, caplog, restore):
    """The thermostat is set up without a PID controller during autotune."""
    entity = await _start_autotune(hass, restore)

    assert "Error adding entity" not in caplog.text
    assert entity._pid_controller is None
    state = hass.states.get("climate.test_thermostat")
    assert state.attributes["autotune_status"] == PIDAutotune.STATE_OFF


async def test_failed_autotune_starts_again(hass, caplog):
    """Without a stable oscillation there are no gains, and autotune goes on."""
    entity = await _start_autotune(hass)
    gains = (entity.kp, entity.ki, entity.kd)

    # A swing of 20 samples whose height keeps changing.
    await _run_autotune(
        entity,
        lambda n: 20 + (1 + 0.9 * math.sin(n / 7)) * math.sin(n * math.pi / 10),
    )

    assert entity._pid_autotune.state == PIDAutotune.STATE_FAILED
    assert "Autotune failed" in caplog.text
    assert (entity.kp, entity.ki, entity.kd) == gains
    assert entity._autotune == "ziegler-nichols"

    entity._trigger_source = "sensor"
    await entity.calc_pid()
    assert entity._pid_autotune.state == PIDAutotune.STATE_RELAY_STEP_UP
    assert entity._pid_autotune.peak_count == 0


async def test_successful_autotune_sets_the_gains(hass):
    """A stable oscillation ends autotune and the PID controller takes over."""
    entity = await _start_autotune(hass)

    await _run_autotune(entity, lambda n: 20 + math.sin(n * math.pi / 10))

    assert entity._autotune == "none"
    assert entity._pid_controller is not None
    assert min(entity.kp, entity.ki, entity.kd) > 0
