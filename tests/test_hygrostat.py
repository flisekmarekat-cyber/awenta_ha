"""Custom software hygrostat tests (stdlib only): python3 -m unittest discover -s tests"""
import asyncio
import importlib.util
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from _load import load  # noqa: E402

const = load("const")
hygrostat = load("hygrostat")


class HygrostatControllerTest(unittest.TestCase):
    def test_hysteresis_deadband_and_transitions(self):
        ctrl = hygrostat.HygrostatController(target=60.0, hysteresis=3.0, low_gear=1, high_gear=3)

        # Starts below target -> normal
        self.assertEqual(ctrl.evaluate(58.0, None), hygrostat.STATE_NORMAL)
        # Reaches target -> boost
        self.assertEqual(ctrl.evaluate(60.0, hygrostat.STATE_NORMAL), hygrostat.STATE_BOOST)
        # Drops inside deadband (58 > 57) -> stays boost
        self.assertEqual(ctrl.evaluate(58.0, hygrostat.STATE_BOOST), hygrostat.STATE_BOOST)
        # Drops to target - hysteresis (57.0) -> normal
        self.assertEqual(ctrl.evaluate(57.0, hygrostat.STATE_BOOST), hygrostat.STATE_NORMAL)
        # Rises inside deadband (59 < 60) -> stays normal
        self.assertEqual(ctrl.evaluate(59.0, hygrostat.STATE_NORMAL), hygrostat.STATE_NORMAL)

    def test_transient_sensor_dropout_preserves_boost_with_last_active_mode(self):
        ctrl = hygrostat.HygrostatController(target=60.0, hysteresis=3.0, low_gear=1, high_gear=3)
        last_active = ctrl.evaluate(62.0, None)
        self.assertEqual(last_active, hygrostat.STATE_BOOST)

        # Sensor briefly drops out -> waiting, caller keeps last_active = STATE_BOOST
        self.assertEqual(ctrl.evaluate(None, last_active), hygrostat.STATE_WAITING)

        # Sensor returns inside deadband (58.5 % > 57 %) -> must stay BOOST, not drop to NORMAL
        self.assertEqual(ctrl.evaluate(58.5, last_active), hygrostat.STATE_BOOST)

    def test_missing_sensor_returns_waiting_and_no_commands(self):
        ctrl = hygrostat.HygrostatController()
        mode = ctrl.evaluate(None, hygrostat.STATE_BOOST)
        self.assertEqual(mode, hygrostat.STATE_WAITING)
        self.assertEqual(ctrl.commands_for_mode(mode, {"power": True, "recuperation_gear_adv": 3}), [])

    def test_commands_boost_from_off_and_no_spam_when_already_set(self):
        ctrl = hygrostat.HygrostatController(target=60, hysteresis=3, low_gear=1, high_gear=3)
        self.assertEqual(
            ctrl.commands_for_mode(hygrostat.STATE_BOOST, {"power": False, "recuperation_gear_adv": 0}),
            [{"act": "send_power_on"}, {"act": "send_gear_number", "gear_nr": 3}],
        )
        # Already running at gear 3 without built-in hygrostat -> no commands
        self.assertEqual(
            ctrl.commands_for_mode(hygrostat.STATE_BOOST, {"power": True, "recuperation_gear_adv": 3, "option": 0}),
            [],
        )

    def test_commands_disable_builtin_hygrostat_when_active(self):
        ctrl = hygrostat.HygrostatController(target=60, hysteresis=3, low_gear=1, high_gear=3)
        self.assertEqual(
            ctrl.commands_for_mode(
                hygrostat.STATE_NORMAL,
                {"power": True, "recuperation_gear_adv": 1, "option": const.OPTION_HYGROSTAT},
            ),
            [{"act": "send_higro_level", "level": 0}, {"act": "send_gear_number", "gear_nr": 1}],
        )

    def test_low_gear_zero_powers_off_unit(self):
        ctrl = hygrostat.HygrostatController(target=60, hysteresis=3, low_gear=0, high_gear=3)
        self.assertEqual(
            ctrl.commands_for_mode(hygrostat.STATE_NORMAL, {"power": True, "recuperation_gear_adv": 3}),
            [{"act": "send_power_off"}],
        )
        self.assertEqual(
            ctrl.commands_for_mode(hygrostat.STATE_NORMAL, {"power": False, "recuperation_gear_adv": 0}),
            [],
        )

    def test_validation_rejects_invalid_ranges(self):
        with self.assertRaises(ValueError):
            hygrostat.HygrostatController(low_gear=2, high_gear=2)
        with self.assertRaises(ValueError):
            hygrostat.HygrostatController(low_gear=3, high_gear=3)
        with self.assertRaises(ValueError):
            hygrostat.HygrostatController(hysteresis=0.1)


def _install_ha_stubs():
    """Minimal Home Assistant stubs so switch.py can be async-tested with stdlib only."""
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_switch = types.ModuleType("homeassistant.components.switch")
    ha_const = types.ModuleType("homeassistant.const")
    ha_core = types.ModuleType("homeassistant.core")
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_restore = types.ModuleType("homeassistant.helpers.restore_state")
    ha_coord = types.ModuleType("homeassistant.helpers.update_coordinator")
    ha_devreg = types.ModuleType("homeassistant.helpers.device_registry")

    class HomeAssistantError(Exception):
        pass

    class SwitchEntity:
        entity_id = "switch.test_custom_hygrostat"
        hass = None

        def async_write_ha_state(self):
            pass

    class ExtraStoredData:
        def as_dict(self):
            raise NotImplementedError

    class RestoreEntity:
        async def async_added_to_hass(self):
            pass

        async def async_will_remove_from_hass(self):
            pass

        async def async_get_last_extra_data(self):
            return None

        async def async_get_last_state(self):
            return None

    class CoordinatorEntity:
        def __init__(self, coordinator):
            self.coordinator = coordinator

        @property
        def available(self):
            return True

        def _handle_coordinator_update(self):
            pass

        async def async_added_to_hass(self):
            pass

        async def async_will_remove_from_hass(self):
            pass

    ha_switch.SwitchEntity = SwitchEntity
    ha_const.STATE_UNAVAILABLE = "unavailable"
    ha_const.STATE_UNKNOWN = "unknown"
    ha_core.callback = lambda fn: fn
    ha_exc.HomeAssistantError = HomeAssistantError
    ha_event.async_track_state_change_event = lambda hass, ids, cb: (lambda: None)
    ha_restore.ExtraStoredData = ExtraStoredData
    ha_restore.RestoreEntity = RestoreEntity
    ha_coord.CoordinatorEntity = CoordinatorEntity
    ha_devreg.DeviceInfo = dict

    stubs = {
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.switch": ha_switch,
        "homeassistant.const": ha_const,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.event": ha_event,
        "homeassistant.helpers.restore_state": ha_restore,
        "homeassistant.helpers.update_coordinator": ha_coord,
        "homeassistant.helpers.device_registry": ha_devreg,
    }
    return stubs, HomeAssistantError


class _FakeState:
    def __init__(self, value):
        self.state = value


class _FakeHass:
    def __init__(self):
        self._states = {}
        self.states = self

    def get(self, entity_id):
        return self._states.get(entity_id)

    def set(self, entity_id, value):
        self._states[entity_id] = _FakeState(value)

    def async_create_task(self, coro):
        return asyncio.create_task(coro)


class _FakeAPI:
    def __init__(self, err_cls):
        self._err_cls = err_cls
        self.is_online = True
        self.fail_next = False
        self.sent = []
        self.status_listeners = []

    def online(self, mac):
        return self.is_online

    def register_status_listener(self, cb):
        self.status_listeners.append(cb)

    async def send(self, mac, payload):
        if self.fail_next:
            self.fail_next = False
            raise self._err_cls("transient send failure")
        self.sent.append((mac, payload))


class _FakeCoordinator:
    def __init__(self, mac, state):
        self.data = {mac: state}


class SwitchRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._saved_modules = dict(sys.modules)
        stubs, self.err_cls = _install_ha_stubs()
        sys.modules.update(stubs)

        comp_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "custom_components", "awenta_ahr"))
        pkg = types.ModuleType("awenta_ahr_pkg")
        pkg.__path__ = [comp_dir]
        pkg.get_hygro_settings = lambda entry: ({}, 3.0, 1, 3)
        sys.modules["awenta_ahr_pkg"] = pkg

        for sub in ("const", "entity", "hygrostat", "switch"):
            spec = importlib.util.spec_from_file_location(f"awenta_ahr_pkg.{sub}", os.path.join(comp_dir, f"{sub}.py"))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[f"awenta_ahr_pkg.{sub}"] = mod
            spec.loader.exec_module(mod)

        self.switch_mod = sys.modules["awenta_ahr_pkg.switch"]
        self.switch_mod.POWER_ON_SETTLE_DELAY = 0.01

    async def asyncTearDown(self):
        for key in list(sys.modules):
            if key not in self._saved_modules:
                del sys.modules[key]
        sys.modules.update(self._saved_modules)

    def _make_switch(self, unit_state=None):
        mac = "8C:4B:14:CA:2A:B4"
        hass = _FakeHass()
        api = _FakeAPI(self.err_cls)
        coord = _FakeCoordinator(mac, unit_state or {"power": True, "recuperation_gear_adv": 1, "option": 0})
        runtime = {"target": 60.0, "switch": None}
        ent = self.switch_mod.AwentaCustomHygrostatSwitch(
            coord, api, mac, "Bedroom", "sensor.room_humidity", 3.0, 1, 3, runtime
        )
        ent.hass = hass
        return ent, hass, api, coord, mac

    async def test_dropout_in_deadband_does_not_drop_boost(self):
        ent, hass, api, coord, mac = self._make_switch()
        hass.set("sensor.room_humidity", "62.0")
        await ent.async_turn_on()
        self.assertEqual([c for _, c in api.sent], [{"act": "send_gear_number", "gear_nr": 3}])
        coord.data[mac]["recuperation_gear_adv"] = 3
        api.sent.clear()

        # Sensor briefly unavailable
        hass.set("sensor.room_humidity", "unavailable")
        await ent.async_evaluate(force=False)
        self.assertEqual(ent.extra_state_attributes["hygrostat_state"], hygrostat.STATE_WAITING)
        self.assertEqual(api.sent, [])

        # Sensor returns inside deadband (58.5 > 57) -> stays boost, does NOT drop to gear 1
        hass.set("sensor.room_humidity", "58.5")
        await ent.async_evaluate(force=False)
        self.assertEqual(ent.extra_state_attributes["hygrostat_state"], hygrostat.STATE_BOOST)
        self.assertEqual(api.sent, [])

        # Drops to 57.0 -> switches back to gear 1
        hass.set("sensor.room_humidity", "57.0")
        await ent.async_evaluate(force=False)
        self.assertEqual([c for _, c in api.sent], [{"act": "send_gear_number", "gear_nr": 1}])

    async def test_send_failure_marks_pending_and_retries_on_next_eval(self):
        ent, hass, api, _, _ = self._make_switch()
        hass.set("sensor.room_humidity", "65.0")
        api.fail_next = True
        await ent.async_turn_on()
        self.assertEqual(api.sent, [])
        self.assertTrue(ent.extra_state_attributes["pending_apply"])

        # Next sensor reading retries and succeeds
        hass.set("sensor.room_humidity", "66.0")
        await ent.async_evaluate(force=False)
        self.assertFalse(ent.extra_state_attributes["pending_apply"])
        self.assertEqual([c for _, c in api.sent], [{"act": "send_gear_number", "gear_nr": 3}])

    async def test_power_on_sequence_waits_and_sends_all_commands(self):
        ent, hass, api, _, _ = self._make_switch(
            {"power": False, "recuperation_gear_adv": 0, "option": const.OPTION_HYGROSTAT}
        )
        hass.set("sensor.room_humidity", "65.0")
        await ent.async_turn_on()
        self.assertEqual(
            [c for _, c in api.sent],
            [
                {"act": "send_power_on"},
                {"act": "send_higro_level", "level": 0},
                {"act": "send_gear_number", "gear_nr": 3},
            ],
        )

    async def test_available_stays_true_when_unit_offline(self):
        ent, hass, api, _, _ = self._make_switch()
        api.is_online = False
        self.assertTrue(ent.available)
        hass.set("sensor.room_humidity", "65.0")
        await ent.async_turn_on()
        self.assertTrue(ent.is_on)
        self.assertTrue(ent.extra_state_attributes["pending_apply"])
        self.assertEqual(api.sent, [])


if __name__ == "__main__":
    unittest.main()
