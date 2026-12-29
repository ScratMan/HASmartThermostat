"""Tests for PID integral stability across setpoint changes, trapezoidal rule (#329), and anti-windup (#326)."""

import pytest

from custom_components.smart_thermostat.pid_controller import PID


def test_pid_setpoint_change_trapezoidal_and_unwinding():
    """Verify no integral kick on setpoint change, proper trapezoidal integration, and unwinding with Ke."""
    # Setup similar to a bathroom configuration:
    # Kp=50, Ki=0.02, Kd=0, Ke=1.5, output bounded between 0 and 100
    pid = PID(kp=50.0, ki=0.02, kd=0.0, ke=1.5, out_min=0.0, out_max=100.0)

    t0 = 10000.0
    # Setpoint 24°C, Ext 15°C -> E = 1.5 * (24 - 15) = +13.5
    ext_15_sp_24 = 13.5

    # 1. t0 (05:30): First sample at 23.8°C for a 24.0°C setpoint (Error = +0.2°C)
    out, updated = pid.calc(
        input_val=23.8,
        set_point=24.0,
        input_time=t0,
        last_input_time=None,
        external=ext_15_sp_24,
    )
    assert updated is True
    assert pid.integral == pytest.approx(0.0)
    assert pid.external == pytest.approx(13.5)
    assert out == pytest.approx(10.0)

    # 2. t1 = t0 + 900s (05:45): New sensor report at 23.9°C (Error = +0.1°C)
    # Trapezoidal rule: average between +0.2 and +0.1 = +0.15°C over 900s
    # dI = 0.02 * 0.15 * 900 = +2.7
    t1 = t0 + 900.0
    out, updated = pid.calc(
        input_val=23.9,
        set_point=24.0,
        input_time=t1,
        last_input_time=t0,
        external=ext_15_sp_24,
    )
    assert pid.integral == pytest.approx(2.7)

    # Simulate an already high integral in steady state before 06:00 (e.g., I = 67.0)
    pid.integral = 67.0

    # 3. t2 = t1 + 900s (06:00:00.000): CLOSING STEP 1 (_async_close_previous_period)
    # Before lowering the setpoint to 21°C, settle the elapsed period using the previous setpoint (24°C)
    # Error remains +0.1°C -> dI = 0.02 * 0.1 * 900 = +1.8 -> I increases to 68.8
    t2 = t1 + 900.0
    out, updated = pid.calc(
        input_val=23.9,
        set_point=24.0,
        input_time=t2,
        last_input_time=t1,
        external=ext_15_sp_24,
    )
    assert pid.integral == pytest.approx(68.8)

    # 4. t2 (06:00:00.001): CLOSING STEP 2 - Apply new setpoint at 21.0°C with dt = 0
    # Error flips to -2.9°C (21.0 - 23.9), but dt=0: the integral MUST NOT DROP!
    # Setpoint 21°C, Ext 15°C -> E = 1.5 * (21 - 15) = +9.0
    # PID output is clamped to (out_min - E) = 0.0 - 9.0 = -9.0 so PID + E = 0.0 in climate
    ext_15_sp_21 = 9.0
    out, updated = pid.calc(
        input_val=23.9,
        set_point=21.0,
        input_time=t2,
        last_input_time=t2,
        external=ext_15_sp_21,
    )
    assert pid.integral == pytest.approx(68.8)
    assert pid.derivative == pytest.approx(0.0)  # No derivative kick
    assert pid.external == pytest.approx(9.0)  # 1.5 * (21.0 - 15.0)
    assert out == pytest.approx(-9.0)  # PID output clamped at out_min - E (-9.0)

    # 5. t3 = t2 + 900s (06:15): Next sensor report during cooldown (23.0°C)
    # Total unclamped output = P (-100) + I (68.8) + E (9.0) = -22.2 <= 0.
    # Output is saturated at 0% with error < 0 -> Anti-windup freezes integral at 68.8
    t3 = t2 + 900.0
    out, updated = pid.calc(
        input_val=23.0,
        set_point=21.0,
        input_time=t3,
        last_input_time=t2,
        external=ext_15_sp_21,
    )
    assert pid.integral == pytest.approx(68.8)
    assert out == pytest.approx(-9.0)

    # 6. t4 = t3 + 1800s (06:45): Room cools further to 22.5°C (Error = -1.5°C)
    # Total unclamped output before integral update = P (-75) + I (68.8) + E (9.0) = +2.8 > 0.
    # System leaves saturation low -> Anti-windup unfreezes!
    # Trapezoid between error at t3 (-2.0°C) and error at t4 (-1.5°C) -> avg = -1.75°C over 1800s
    # dI = 0.02 * (-1.75) * 1800 = -63.0 -> I = 68.8 - 63.0 = 5.8
    t4 = t3 + 1800.0
    out, updated = pid.calc(
        input_val=22.5,
        set_point=21.0,
        input_time=t4,
        last_input_time=t3,
        external=ext_15_sp_21,
    )
    assert pid.integral == pytest.approx(5.8)
    assert out == pytest.approx(-9.0)


def test_trapezoidal_rule_sudden_heat_spike():
    """Verify #329: sudden heat spike after a long stable period uses average error."""
    pid = PID(kp=10.0, ki=0.007, kd=0.0, out_min=0.0, out_max=100.0)
    t0 = 1000.0

    # Temperature stable at 19.96°C for a 20.0°C setpoint (Error = +0.04°C)
    pid.calc(input_val=19.96, set_point=20.0, input_time=t0, last_input_time=None)
    pid.integral = 7.9

    # 55 minutes later (3292s), an oven raises room temperature to 20.57°C (Error = -0.57°C)
    # Without trapezoid: 7.9 + 0.007 * (-0.57) * 3292 = -5.23 (sharp drop)
    # With trapezoid: average = 0.5 * (0.04 - 0.57) = -0.265°C
    # dI = 0.007 * (-0.265) * 3292 = -6.10666 -> I = 7.9 - 6.10666 = 1.79334
    t1 = t0 + 3292.0
    pid.calc(input_val=20.57, set_point=20.0, input_time=t1, last_input_time=t0)
    assert pid.integral == pytest.approx(1.79334, rel=1e-4)


def test_clear_samples_preserve_or_reset_integral():
    """Verify clear_samples preserves integral when clear_integral=False and resets it when True."""
    pid = PID(kp=10.0, ki=0.02, kd=1.0, ke=0.5, out_min=0.0, out_max=100.0)
    t0 = 1000.0

    # 1. Establish an active heating state with accumulated integral
    # Setpoint 20°C, Ext 10°C -> E = 0.5 * (20 - 10) = +5.0
    ext_10_sp_20 = 5.0
    pid.calc(
        input_val=19.0,
        set_point=20.0,
        input_time=t0,
        last_input_time=None,
        external=ext_10_sp_20,
    )
    t1 = t0 + 500.0
    pid.calc(
        input_val=19.0,
        set_point=20.0,
        input_time=t1,
        last_input_time=t0,
        external=ext_10_sp_20,
    )

    assert pid.integral == pytest.approx(10.0)  # 0.02 * 1.0 * 500
    assert pid.external == pytest.approx(5.0)  # 0.5 * (20 - 10)

    # 2. Simulate temporary OFF mode (e.g., open window): preserve integral, reset timing/error history
    pid.clear_samples(clear_integral=False)
    assert pid.integral == pytest.approx(10.0)

    # 3. Resume heating after window closes (room dropped to 18.0°C)
    # First sample after clear_samples must not integrate the OFF duration, nor compute derivative spike,
    # and must use exact error (+2.0°C) without averaging with pre-OFF _last_error.
    t2 = t1 + 600.0
    pid.calc(
        input_val=18.0,
        set_point=20.0,
        input_time=t2,
        last_input_time=None,
        external=ext_10_sp_20,
    )
    assert pid.integral == pytest.approx(10.0)
    assert pid.derivative == pytest.approx(0.0)

    # Next sample 100s later (18.5°C -> error +1.5°C): trapezoid uses (2.0 + 1.5) / 2 = 1.75°C
    # dI = 0.02 * 1.75 * 100 = +3.5 -> I becomes 13.5
    t3 = t2 + 100.0
    pid.calc(
        input_val=18.5,
        set_point=20.0,
        input_time=t3,
        last_input_time=t2,
        external=ext_10_sp_20,
    )
    assert pid.integral == pytest.approx(13.5)

    # 4. Full reset (e.g., switching from HEAT to COOL): clear_integral=True
    pid.clear_samples(clear_integral=True)
    assert pid.integral == pytest.approx(0.0)


def test_negative_integral_is_kept_while_external_is_unknown():
    """Without a known E the bound out_min - E cannot be evaluated, so I is not clamped to 0."""
    pid = PID(kp=10.0, ki=0.001, kd=0.0, ke=1.5, out_min=0.0, out_max=100.0)
    pid.integral = -12.0

    pid.calc(input_val=20.0, set_point=20.0, input_time=10000.0, external=None)

    assert pid.integral == pytest.approx(-12.0)

    pid.calc(
        input_val=20.0,
        set_point=20.0,
        input_time=10900.0,
        last_input_time=10000.0,
        external=8.0,
    )

    assert pid.integral == pytest.approx(-8.0)


@pytest.mark.parametrize(
    ("initial_filter", "runtime_filter", "peak", "next_sample"),
    [(0, 900, 1.5, 1.125), (900, 0, 6.0, 0.0)],
)
def test_runtime_derivative_filter(initial_filter, runtime_filter, peak, next_sample):
    """Changing the filter affects the next temperature step and its decay (#370)."""
    pid = PID(
        kp=20, ki=0.001, kd=18000, sampling_period=300, derivative_filter=initial_filter
    )
    pid.calc(21.5, set_point=22, input_time=1000)
    pid.derivative_filter = runtime_filter

    pid.calc(21.4, set_point=22, input_time=1300)
    assert pid.derivative == pytest.approx(peak)

    pid.calc(21.4, set_point=22, input_time=1600)
    assert pid.derivative == pytest.approx(next_sample)
