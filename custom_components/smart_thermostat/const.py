"""Constants for Smart Thermostat."""

from homeassistant.const import Platform

DOMAIN = "smart_thermostat"
PLATFORMS = [Platform.CLIMATE]

DEFAULT_NAME = "Smart Thermostat"
DEFAULT_MIN_TEMP = 7
DEFAULT_MAX_TEMP = 28
DEFAULT_TARGET_TEMP = 20
DEFAULT_OUTPUT_PRECISION = 1
DEFAULT_OUTPUT_MIN = 0
DEFAULT_OUTPUT_MAX = 100
DEFAULT_OUT_CLAMP_LOW = 0
DEFAULT_OUT_CLAMP_HIGH = 100
DEFAULT_PWM = "00:15:00"
DEFAULT_FORCE_PWM_MODE = False
DEFAULT_MIN_CYCLE_DURATION = "00:00:00"
DEFAULT_SAMPLING_PERIOD = "00:00:00"
DEFAULT_LOOKBACK = "02:00:00"
DEFAULT_SENSOR_STALL = "06:00:00"
DEFAULT_KEEP_ALIVE = {"hours": 0, "minutes": 1, "seconds": 0}
DEFAULT_PWM_DURATION = {"hours": 0, "minutes": 15, "seconds": 0}
DEFAULT_MIN_CYCLE_DURATION_DURATION = {"hours": 0, "minutes": 0, "seconds": 0}
DEFAULT_SAMPLING_PERIOD_DURATION = {"hours": 0, "minutes": 0, "seconds": 0}
DEFAULT_LOOKBACK_DURATION = {"hours": 2, "minutes": 0, "seconds": 0}
DEFAULT_SENSOR_STALL_DURATION = {"hours": 6, "minutes": 0, "seconds": 0}
DEFAULT_TOLERANCE = 0.3
DEFAULT_OUTPUT_DEADBAND = 0.0
DEFAULT_ERROR_DEADBAND = 0.0
DEFAULT_KP = 100
DEFAULT_KI = 0
DEFAULT_KD = 0
DEFAULT_KE = 0
DEFAULT_ALLOW_NEGATIVE_INTEGRAL = True
DEFAULT_AUTOTUNE = "none"
DEFAULT_NOISEBAND = 0.5
DEFAULT_OUTPUT_SAFETY = 5.0
DEFAULT_OVERSHOOT_PROTECTION = False
DEFAULT_PRESET_SYNC_MODE = "none"
DEFAULT_DERIVATIVE_FILTER = "00:00:00"
DEFAULT_DERIVATIVE_FILTER_DURATION = {"hours": 0, "minutes": 0, "seconds": 0}

CONF_HEATER = "heater"
CONF_COOLER = "cooler"
CONF_INVERT_HEATER = "invert_heater"
CONF_SENSOR = "target_sensor"
CONF_OUTDOOR_SENSOR = "outdoor_sensor"
CONF_MIN_TEMP = "min_temp"
CONF_MAX_TEMP = "max_temp"
CONF_TARGET_TEMP = "target_temp"
CONF_HOT_TOLERANCE = "hot_tolerance"
CONF_COLD_TOLERANCE = "cold_tolerance"
CONF_OUTPUT_DEADBAND = "output_deadband"
CONF_ERROR_DEADBAND = "error_deadband"
CONF_AC_MODE = "ac_mode"
CONF_FORCE_OFF_STATE = "force_off_state"
CONF_MIN_CYCLE_DURATION = "min_cycle_duration"
CONF_MIN_OFF_CYCLE_DURATION = "min_off_cycle_duration"
CONF_MIN_CYCLE_DURATION_PID_OFF = "min_cycle_duration_pid_off"
CONF_MIN_OFF_CYCLE_DURATION_PID_OFF = "min_off_cycle_duration_pid_off"

CONF_MIN_CYCLE_DURATION_COOL = "min_cycle_duration_cool"
CONF_MIN_OFF_CYCLE_DURATION_COOL = "min_off_cycle_duration_cool"
CONF_MIN_CYCLE_DURATION_PID_OFF_COOL = "min_cycle_duration_pid_off_cool"
CONF_MIN_OFF_CYCLE_DURATION_PID_OFF_COOL = "min_off_cycle_duration_pid_off_cool"

CONF_KEEP_ALIVE = "keep_alive"
CONF_SAMPLING_PERIOD = "sampling_period"
CONF_SENSOR_STALL = "sensor_stall"
CONF_OUTPUT_SAFETY = "output_safety"
CONF_OVERSHOOT_PROTECTION = "overshoot_protection"
CONF_INITIAL_HVAC_MODE = "initial_hvac_mode"
CONF_PRESET_SYNC_MODE = "preset_sync_mode"
CONF_AWAY_TEMP = "away_temp"
CONF_ECO_TEMP = "eco_temp"
CONF_BOOST_TEMP = "boost_temp"
CONF_COMFORT_TEMP = "comfort_temp"
CONF_HOME_TEMP = "home_temp"
CONF_SLEEP_TEMP = "sleep_temp"
CONF_ACTIVITY_TEMP = "activity_temp"
CONF_PRECISION = "precision"
CONF_TARGET_TEMP_STEP = "target_temp_step"
CONF_OUTPUT_PRECISION = "output_precision"
CONF_OUTPUT_MIN = "output_min"
CONF_OUTPUT_MAX = "output_max"
CONF_OUT_CLAMP_LOW = "out_clamp_low"
CONF_OUT_CLAMP_HIGH = "out_clamp_high"
CONF_ALLOW_NEGATIVE_INTEGRAL = "allow_negative_integral"

CONF_OUTPUT_MIN_COOL = "output_min_cool"
CONF_OUTPUT_MAX_COOL = "output_max_cool"
CONF_OUT_CLAMP_LOW_COOL = "out_clamp_low_cool"
CONF_OUT_CLAMP_HIGH_COOL = "out_clamp_high_cool"

CONF_KP = "kp"
CONF_KI = "ki"
CONF_KD = "kd"
CONF_KE = "ke"
CONF_PWM = "pwm"
CONF_FORCE_PWM_MODE = "force_pwm_mode"

CONF_KP_COOL = "kp_cool"
CONF_KI_COOL = "ki_cool"
CONF_KD_COOL = "kd_cool"
CONF_KE_COOL = "ke_cool"
CONF_PWM_COOL = "pwm_cool"

CONF_BOOST_PID_OFF = "boost_pid_off"
CONF_AUTOTUNE = "autotune"
CONF_NOISEBAND = "noiseband"
CONF_LOOKBACK = "lookback"
CONF_DEBUG = "debug"
CONF_DERIVATIVE_FILTER = "derivative_filter"

AUTOTUNE_OPTIONS = [
    "none",
    "ziegler-nichols",
    "tyreus-luyben",
    "ciancone-marlin",
    "pessen-integral",
    "some-overshoot",
    "no-overshoot",
    "brewing",
]
