import logging
import math
from collections import deque, namedtuple
from time import time

_LOGGER = logging.getLogger(__name__)


# Based on Arduino PID Library
# See https://github.com/br3ttb/Arduino-PID-Library
class PID:
    error: float

    def __init__(
        self,
        kp,
        ki,
        kd,
        ke=0,
        out_min=float("-inf"),
        out_max=float("+inf"),
        sampling_period=0,
        derivative_filter=0,
        error_deadband=0.0,
        allow_negative_integral: bool = True,
    ):
        """A proportional-integral-derivative controller.
        :param kp: Proportional coefficient.
        :type kp: float
        :param ki: Integral coefficient.
        :type ki: float
        :param kd: Derivative coefficient.
        :type kd: float
        :param ke: Outdoor temperature compensation coefficient.
        :type ke: float
        :param out_min: Lower output limit for integral anti-windup clamping.
        :type out_min: float
        :param out_max: Upper output limit for integral anti-windup clamping.
        :type out_max: float
        :param sampling_period: Time period between two PID calculations in seconds.
        :type sampling_period: float
        :param derivative_filter: Time constant for the derivative filter.
        :type derivative_filter: float
        :param error_deadband: Temperature error deadband where error is considered as null
        :type error_deadband: float
        """
        if kp is None:
            raise ValueError("kp must be specified")
        if ki is None:
            raise ValueError("ki must be specified")
        if kd is None:
            raise ValueError("kd must be specified")
        if out_min >= out_max:
            raise ValueError("out_min must be less than out_max")

        self._Kp = kp
        self._Ki = ki
        self._Kd = kd
        self._Ke = ke
        self._out_min = out_min
        self._out_max = out_max
        self._proportional = 0.0
        self._integral = 0.0
        self._derivative = 0.0
        self._last_set_point = 0
        self._set_point = 0
        self._input = None
        self._input_time = None
        self._last_input = None
        self._last_input_time = None
        self._last_error = None
        self._error = 0
        self._input_diff = 0
        self._dext = 0
        self._dt = 0
        self._last_output = 0
        self._output = 0
        self._external = 0
        self._sampling_period = sampling_period
        self._derivative_filter = derivative_filter
        self._error_deadband = float(error_deadband)
        self._allow_negative_integral = allow_negative_integral

    @property
    def out_max(self):
        return self._out_max

    @out_max.setter
    def out_max(self, out_max):
        self._out_max = out_max

    @property
    def out_min(self):
        return self._out_min

    @out_min.setter
    def out_min(self, out_min):
        self._out_min = out_min

    @property
    def sampling_period(self):
        return self._sampling_period

    @property
    def derivative_filter(self):
        """Return the derivative filter time constant in seconds."""
        return self._derivative_filter

    @derivative_filter.setter
    def derivative_filter(self, value):
        self._derivative_filter = value

    @property
    def error(self):
        return self._error

    @property
    def proportional(self):
        return self._proportional

    @property
    def integral(self):
        return self._integral

    @integral.setter
    def integral(self, i):
        assert isinstance(i, float), "Integral should be a float"
        self._integral = i

    @property
    def derivative(self):
        return self._derivative

    @property
    def external(self):
        return self._external

    @property
    def dt(self):
        return self._dt

    def set_pid_param(self, kp=None, ki=None, kd=None, ke=None, error_deadband=None):
        """Set PID parameters dynamically."""
        if kp is not None and isinstance(kp, (int, float)):
            self._Kp = kp
        if ki is not None and isinstance(ki, (int, float)):
            self._Ki = ki
        if kd is not None and isinstance(kd, (int, float)):
            self._Kd = kd
        if ke is not None and isinstance(ke, (int, float)):
            self._Ke = ke
        if error_deadband is not None and isinstance(error_deadband, (int, float)):
            self._error_deadband = float(error_deadband)

    def clear_samples(self, clear_integral=False):
        """Clear the samples values and timestamp to restart PID from clean state after
        a switch off of the thermostat."""
        self._input = None
        self._input_time = None
        self._last_input = None
        self._last_input_time = None
        self._last_error = None
        self._derivative = 0.0
        if clear_integral:
            self._integral = 0.0

    def calc(
        self, input_val, set_point, input_time=None, last_input_time=None, external=0.0
    ):
        """Adjusts and holds the given setpoint.

        Args:
            input_val (float): The input value.
            set_point (float): The target value.
            input_time (float): The timestamp in seconds of the input value to compute dt.
            last_input_time (float): The timestamp in seconds of the previous input value to compute dt.
            external (float | None): The external temperature compensation computed by the thermostat.
                None means the compensation is not known yet (outdoor sensor without a reading):
                it counts as 0 in the output and the integral is not clamped to bounds that depend on it.

        Returns:
            A tuple of (output, changed_flag). Output is the raw sum (clamping handled downstream).
        """
        self._last_input = self._input
        self._last_input_time = (
            last_input_time if last_input_time is not None else self._input_time
        )
        self._last_output = self._output

        # Refresh with actual values
        self._input = input_val
        self._input_time = input_time
        self._last_set_point = self._set_point
        self._set_point = set_point

        # Compute working error variables
        self._error = set_point - input_val
        if abs(self._error) <= self._error_deadband:
            self._error = 0.0
        if self._last_input is not None:
            self._input_diff = self._input - self._last_input
        else:
            self._input_diff = 0
        if (
            self._last_input_time is not None
            and self._input_time > self._last_input_time
        ):
            self._dt = self._input_time - self._last_input_time
        else:
            self._dt = 0

        # Store external feedforward passed directly from climate component
        self._external = float(external) if external is not None else 0.0

        # 1. Compute P and D terms for the current instant
        self._proportional = self._Kp * self._error

        if self._Kd and self._dt > 0 and self._last_input is not None:
            raw_derivative = -(self._Kd * self._input_diff) / self._dt
            if self._derivative_filter > 0:
                alpha = self._dt / (self._derivative_filter + self._dt)
                self._derivative = (
                    1.0 - alpha
                ) * self._derivative + alpha * raw_derivative
            else:
                self._derivative = raw_derivative
        else:
            self._derivative = 0.0

        # 2. Evaluate total unclamped control output with CURRENT integral
        total_output_unclamped = (
            self._proportional + self._integral + self._derivative + self._external
        )

        # 3. Anti-windup check on total output
        saturated_high = total_output_unclamped >= self._out_max
        saturated_low = total_output_unclamped <= self._out_min

        # Freeze integral accumulation if output is saturated in the direction of the error
        winding_up_high = saturated_high and self._error > 0
        winding_up_low = saturated_low and self._error < 0

        # 4. Conditionally update integral
        if not (winding_up_high or winding_up_low) and self._dt > 0:
            if self._last_error is not None:
                effective_error = 0.5 * (self._error + self._last_error)
            else:
                effective_error = self._error
            self._integral += self._Ki * effective_error * self._dt

        # 5. Apply mode-dependent integral bounds (out_min - E <= I <= out_max - E)
        if self._allow_negative_integral:
            i_min = self.out_min - self._external
            i_max = self.out_max - self._external
        else:
            i_min = self.out_min
            i_max = self.out_max

        if i_min > i_max:
            i_min, i_max = i_max, i_min

        integral_bounds_known = (
            external is not None or not self._allow_negative_integral
        )
        if self._Ki and integral_bounds_known:
            self._integral = max(min(self._integral, i_max), i_min)

        # 6. Final PID Output
        output = self._proportional + self._integral + self._derivative
        out_min = self.out_min - self._external
        out_max = self.out_max - self._external
        self._output = max(out_min, min(output, out_max))
        self._last_error = self._error
        return self._output, True


# Based on a fork of Arduino PID AutoTune Library
# See https://github.com/t0mpr1c3/Arduino-PID-AutoTune-Library
class PIDAutotune:
    """Determines viable parameters for a PID controller.

    Args:
        setpoint (float): The target value.
        out_step (float): The value by which the output will be
            increased/decreased when stepping up/down.
        sampletime (float): The interval between run() calls.
        loockback (float): The reference period for local minima/maxima.
        out_min (float): Lower output limit.
        out_max (float): Upper output limit.
        noiseband (float): Determines by how much the input value must
            overshoot/undershoot the setpoint before the state changes.
        time (function): A function which returns the current time in seconds.
    """

    PIDParams = namedtuple("PIDParams", ["Kp", "Ki", "Kd"])

    PEAK_AMPLITUDE_TOLERANCE = 0.05
    STATE_OFF = "off"
    STATE_RELAY_STEP_UP = "relay step up"
    STATE_RELAY_STEP_DOWN = "relay step down"
    STATE_SUCCEEDED = "succeeded"
    STATE_FAILED = "failed"

    _tuning_rules = {
        # rule: [Kp_divisor, Ki_divisor, Kd_divisor]
        "ziegler-nichols": [34, 40, 160],
        "tyreus-luyben": [44, 9, 126],
        "ciancone-marlin": [66, 88, 162],
        "pessen-integral": [28, 50, 133],
        "some-overshoot": [60, 40, 60],
        "no-overshoot": [100, 40, 60],
        "brewing": [2.5, 6, 380],
    }

    def __init__(
        self,
        out_step=10,
        lookback=60,
        out_min=float("-inf"),
        out_max=float("inf"),
        noiseband=0.5,
        time_func=time,
    ):
        if out_step < 1:
            raise ValueError("out_step must be greater or equal to 1")
        if out_min >= out_max:
            raise ValueError("out_min must be less than out_max")

        self._time = time_func
        self._sampletime = None
        self._last_sample_time = None
        self._sample_time_calc = []
        self._lookback = lookback
        self._inputs = deque(maxlen=10)
        self._inputs_timestamps = deque(maxlen=10)
        self._setpoint = None
        self._outputstep = out_step
        self._noiseband = noiseband
        self._out_min = out_min
        self._out_max = out_max
        self._state = PIDAutotune.STATE_OFF
        self._peak_timestamps = deque(maxlen=5)
        self._peaks = deque(maxlen=5)
        self._output = 0
        self._last_run_timestamp = 0
        self._peak_type = 0
        self._peak_count = 0
        self._initial_output = 0
        self._induced_amplitude = 0
        self._Ku = 0
        self._Pu = 0

    @property
    def state(self):
        """Get the current state."""
        return self._state

    @property
    def output(self):
        """Get the last output value."""
        return self._output

    @property
    def tuning_rules(self):
        """Get a list of all available tuning rules."""
        return self._tuning_rules.keys()

    @property
    def set_point(self):
        """Get the reference set point"""
        return self._setpoint

    @property
    def sample_time(self):
        """Get the sample time considered"""
        return self._sampletime

    @property
    def peak_count(self):
        """Get the number of peaks found"""
        return self._peak_count

    @property
    def buffer_full(self):
        """Get the filling percentage of the buffer"""
        if self._inputs is None or float(self._inputs.maxlen) == 0:
            return 0
        return len(self._inputs) / float(self._inputs.maxlen)

    @property
    def buffer_length(self):
        """Get the total length of buffer"""
        if self._inputs is None:
            return 0
        return self._inputs.maxlen

    def get_pid_parameters(self, tuning_rule="ziegler-nichols"):
        """Get PID parameters.

        Args:
            tuning_rule (str): Sets the rule which should be used to calculate
                the parameters.
        """
        divisors = self._tuning_rules[tuning_rule]
        kp = self._Ku / divisors[0]
        ki = kp / (self._Pu / divisors[1])
        kd = kp * (self._Pu / divisors[2])
        return PIDAutotune.PIDParams(kp, ki, kd)

    def run(self, input_val, set_point, now=None):
        """To autotune a system, this method must be called periodically.

        Args:
            input_val (float): The input value.
            set_point (float): The target value to be considered.

        Returns:
            `true` if tuning is finished, otherwise `false`.
        """
        if now is None:
            now = self._time()
        if self._sampletime is None:
            # sample time is not defined, use first 5 temperature samples to measure it.
            if self._last_sample_time is None:
                self._last_sample_time = now
                return False
            self._sample_time_calc.append(now - self._last_sample_time)
            self._last_sample_time = now
            if len(self._sample_time_calc) < self._inputs.maxlen:
                return False
            self._sampletime = sum(self._sample_time_calc[5::]) / len(
                self._sample_time_calc[5::]
            )
            self._setpoint = set_point
            self._inputs = deque(maxlen=round(self._lookback / self._sampletime))
            self._inputs_timestamps = deque(
                maxlen=round(self._lookback / self._sampletime)
            )

        if self._state in [
            PIDAutotune.STATE_OFF,
            PIDAutotune.STATE_SUCCEEDED,
            PIDAutotune.STATE_FAILED,
        ]:
            self._init_tuner(input_val, now)
        elif (
            now - self._last_run_timestamp
        ) < self._sampletime - 0.90:  # keep a 10% margin
            return False

        # check input and change relay state if necessary
        if (
            self._state == PIDAutotune.STATE_RELAY_STEP_UP
            and input_val > self._setpoint + self._noiseband
        ):
            self._state = PIDAutotune.STATE_RELAY_STEP_DOWN
            _LOGGER.debug("switched state: %s", self._state)
            _LOGGER.debug("input: %.1f", input_val)
        elif (
            self._state == PIDAutotune.STATE_RELAY_STEP_DOWN
            and input_val < self._setpoint - self._noiseband
        ):
            self._state = PIDAutotune.STATE_RELAY_STEP_UP
            _LOGGER.debug("switched state: %s", self._state)
            _LOGGER.debug("input: %.1f", input_val)

        # set output
        if self._state == PIDAutotune.STATE_RELAY_STEP_UP:
            self._output = self._initial_output + self._outputstep
        elif self._state == PIDAutotune.STATE_RELAY_STEP_DOWN:
            self._output = self._initial_output - self._outputstep

        # respect output limits
        self._output = min(self._output, self._out_max)
        self._output = max(self._output, self._out_min)

        # identify peaks
        is_max = True
        is_min = True

        for val in self._inputs:
            is_max = is_max and (input_val >= val)
            is_min = is_min and (input_val <= val)

        self._inputs.append(input_val)
        self._inputs_timestamps.append(now)
        self._last_run_timestamp = now

        # we don't want to trust the maxes or mins until the input array is full
        if len(self._inputs) < self._inputs.maxlen:
            return False

        return self.analysis()
        # increment peak count and record peak time for maxima and minima

    def _init_tuner(self, inputValue, timestamp):
        self._peak_type = 0
        self._peak_count = 0
        self._output = 0
        self._initial_output = 0
        self._Ku = 0
        self._Pu = 0
        self._inputs.clear()
        self._peaks.clear()
        self._peak_timestamps.clear()
        # self._peak_timestamps.append(timestamp)
        self._state = PIDAutotune.STATE_RELAY_STEP_UP

    def analysis(self):
        for index in range(self._inputs.maxlen):
            input_val = self._inputs[index]
            now = self._inputs_timestamps[index]
            # identify peaks
            is_max = True
            is_min = True

            for val in self._inputs:
                is_max = is_max and (input_val >= val)
                is_min = is_min and (input_val <= val)

            # increment peak count and record peak time for maxima and minima
            inflection = False

            # peak types:
            # -1: minimum
            # +1: maximum
            if is_max:
                if self._peak_type == -1:
                    inflection = True
                self._peak_type = 1
            elif is_min:
                if self._peak_type == 1:
                    inflection = True
                self._peak_type = -1

            # update peak times and values
            if inflection:
                self._peak_count += 1
                self._peaks.append(input_val)
                self._peak_timestamps.append(now)
                _LOGGER.debug("found peak: %.1f", input_val)
                _LOGGER.debug("peak count: %i", self._peak_count)

            # check for convergence of induced oscillation
            # convergence of amplitude assessed on last 4 peaks (1.5 cycles)
            self._induced_amplitude = 0

            if inflection and (self._peak_count > 4):
                abs_max = self._peaks[-2]
                abs_min = self._peaks[-2]
                for i in range(0, len(self._peaks) - 2):
                    self._induced_amplitude += abs(self._peaks[i] - self._peaks[i + 1])
                    abs_max = max(self._peaks[i], abs_max)
                    abs_min = min(self._peaks[i], abs_min)

                self._induced_amplitude /= 6.0

                # check convergence criterion for amplitude of induced oscillation
                amplitude_dev = (
                    0.5 * (abs_max - abs_min) - self._induced_amplitude
                ) / self._induced_amplitude

                _LOGGER.debug("amplitude: %.2f", self._induced_amplitude)
                _LOGGER.debug("amplitude deviation: %.2f", amplitude_dev)

                if amplitude_dev < PIDAutotune.PEAK_AMPLITUDE_TOLERANCE:
                    self._state = PIDAutotune.STATE_SUCCEEDED

            # if the autotune has not already converged
            # terminate after 10 cycles
            if self._peak_count >= 20:
                self._output = 0
                self._state = PIDAutotune.STATE_FAILED
                return True

            if self._state == PIDAutotune.STATE_SUCCEEDED:
                self._output = 0

                # calculate ultimate gain
                self._Ku = 4.0 * self._outputstep / (self._induced_amplitude * math.pi)

                # calculate ultimate period in seconds
                period1 = self._peak_timestamps[3] - self._peak_timestamps[1]
                period2 = self._peak_timestamps[4] - self._peak_timestamps[2]
                self._Pu = 0.5 * (period1 + period2)
                return True
            return False
