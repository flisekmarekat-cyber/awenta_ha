"""Software hygrostat logic with hysteresis for an external (or chosen) humidity sensor.

Pure Python, no Home Assistant imports so it can be unit-tested with stdlib only.
"""
try:
    from .const import (
        DEFAULT_HYGRO_HIGH_GEAR,
        DEFAULT_HYGRO_HYSTERESIS,
        DEFAULT_HYGRO_LOW_GEAR,
        DEFAULT_HYGRO_TARGET,
        OPTION_HYGROSTAT,
    )
except ImportError:  # imported as a top-level module (tests)
    from const import (
        DEFAULT_HYGRO_HIGH_GEAR,
        DEFAULT_HYGRO_HYSTERESIS,
        DEFAULT_HYGRO_LOW_GEAR,
        DEFAULT_HYGRO_TARGET,
        OPTION_HYGROSTAT,
    )

STATE_DISABLED = "disabled"
STATE_WAITING = "waiting_for_sensor"
STATE_NORMAL = "normal"
STATE_BOOST = "boost"


class HygrostatController:
    """Two-point hysteresis controller producing minimal Awenta API commands."""

    def __init__(
        self,
        target=DEFAULT_HYGRO_TARGET,
        hysteresis=DEFAULT_HYGRO_HYSTERESIS,
        low_gear=DEFAULT_HYGRO_LOW_GEAR,
        high_gear=DEFAULT_HYGRO_HIGH_GEAR,
    ):
        self.target = float(target)
        self.hysteresis = float(hysteresis)
        self.low_gear = int(low_gear)
        self.high_gear = int(high_gear)

        if not (0.5 <= self.hysteresis <= 15.0):
            raise ValueError("hysteresis must be between 0.5 and 15.0")
        if self.low_gear not in (0, 1, 2):
            raise ValueError("low_gear must be 0 (off), 1, or 2")
        if self.high_gear not in (2, 3):
            raise ValueError("high_gear must be 2 or 3")
        if self.low_gear >= self.high_gear:
            raise ValueError("low_gear must be lower than high_gear")

    def evaluate(self, humidity, last_active_mode=None):
        """Return STATE_BOOST, STATE_NORMAL, or STATE_WAITING based on humidity and hysteresis.

        `last_active_mode` should hold the last confirmed active mode (STATE_NORMAL or STATE_BOOST) so that a
        temporary sensor dropout (humidity=None -> STATE_WAITING) does not break the hysteresis deadband.
        """
        if humidity is None:
            return STATE_WAITING

        humidity = float(humidity)
        low_threshold = self.target - self.hysteresis

        if humidity >= self.target:
            return STATE_BOOST
        if humidity <= low_threshold:
            return STATE_NORMAL

        # Deadband: preserve the previous active mode; default to normal if starting inside the band.
        if last_active_mode == STATE_BOOST:
            return STATE_BOOST
        return STATE_NORMAL

    def commands_for_mode(self, mode, unit_state):
        """Return the minimal list of Awenta command dicts required to reach `mode`."""
        if mode not in (STATE_BOOST, STATE_NORMAL):
            return []

        unit_state = unit_state or {}
        is_on = bool(unit_state.get("power", False))
        current_gear = unit_state.get("recuperation_gear_adv", 0)
        builtin_hygro = unit_state.get("option") == OPTION_HYGROSTAT

        desired_gear = self.high_gear if mode == STATE_BOOST else self.low_gear
        commands = []

        if desired_gear == 0:
            if is_on:
                commands.append({"act": "send_power_off"})
            return commands

        if not is_on:
            commands.append({"act": "send_power_on"})

        # Disable the unit's built-in hygrostat so it does not override the manual gear.
        if builtin_hygro:
            commands.append({"act": "send_higro_level", "level": 0})

        if not is_on or builtin_hygro or current_gear != desired_gear:
            commands.append({"act": "send_gear_number", "gear_nr": desired_gear})

        return commands
