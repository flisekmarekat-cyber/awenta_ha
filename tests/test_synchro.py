"""Synchro switch and Cloud API debug logging tests (stdlib only)."""
import importlib.util
import json
import logging
import os
import sys
import types
import unittest


def _install_stubs():
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_button = types.ModuleType("homeassistant.components.button")
    ha_switch = types.ModuleType("homeassistant.components.switch")
    ha_const = types.ModuleType("homeassistant.const")
    ha_core = types.ModuleType("homeassistant.core")
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_aio = types.ModuleType("homeassistant.helpers.aiohttp_client")
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_restore = types.ModuleType("homeassistant.helpers.restore_state")
    ha_coord = types.ModuleType("homeassistant.helpers.update_coordinator")
    ha_devreg = types.ModuleType("homeassistant.helpers.device_registry")
    ha_util = types.ModuleType("homeassistant.util")
    ha_ssl = types.ModuleType("homeassistant.util.ssl")
    ws_mod = types.ModuleType("websockets")

    class HomeAssistantError(Exception):
        pass

    class ButtonEntity:
        pass

    class SwitchEntity:
        pass

    class ExtraStoredData:
        def as_dict(self):
            raise NotImplementedError

    class RestoreEntity:
        pass

    class CoordinatorEntity:
        def __init__(self, coordinator):
            self.coordinator = coordinator

        @property
        def available(self):
            return True

    ha_button.ButtonEntity = ButtonEntity
    ha_switch.SwitchEntity = SwitchEntity
    ha_const.STATE_UNAVAILABLE = "unavailable"
    ha_const.STATE_UNKNOWN = "unknown"
    ha_core.callback = lambda fn: fn
    ha_exc.HomeAssistantError = HomeAssistantError
    ha_aio.async_get_clientsession = lambda hass: None
    ha_event.async_track_state_change_event = lambda hass, ids, cb: (lambda: None)
    ha_restore.ExtraStoredData = ExtraStoredData
    ha_restore.RestoreEntity = RestoreEntity
    ha_coord.CoordinatorEntity = CoordinatorEntity
    ha_devreg.DeviceInfo = dict
    ha_ssl.get_default_context = lambda: None

    return {
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.button": ha_button,
        "homeassistant.components.switch": ha_switch,
        "homeassistant.const": ha_const,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.aiohttp_client": ha_aio,
        "homeassistant.helpers.event": ha_event,
        "homeassistant.helpers.restore_state": ha_restore,
        "homeassistant.helpers.update_coordinator": ha_coord,
        "homeassistant.helpers.device_registry": ha_devreg,
        "homeassistant.util": ha_util,
        "homeassistant.util.ssl": ha_ssl,
        "websockets": ws_mod,
    }, HomeAssistantError


class _FakeAPI:
    def __init__(self, supports_synchro):
        self.supports_synchro = supports_synchro
        self.devices = [{"mac": "7C:87:CE:07:B7:B8", "name": "sypialnia"}]
        self.sent = []

    def online(self, mac):
        return True

    async def send(self, mac, payload):
        self.sent.append((mac, payload))


class _FakeWS:
    def __init__(self):
        self.messages = []

    async def send(self, text):
        self.messages.append(text)


class SynchroAndCloudAPITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._saved_modules = dict(sys.modules)
        stubs, self.err_cls = _install_stubs()
        sys.modules.update(stubs)

        comp_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "custom_components", "awenta_ahr"))
        pkg = types.ModuleType("awenta_ahr_synchro_pkg")
        pkg.__path__ = [comp_dir]
        pkg.get_hygro_settings = lambda entry: ({}, 3.0, 1, 3)
        sys.modules["awenta_ahr_synchro_pkg"] = pkg

        for sub in ("const", "entity", "hygrostat", "button", "switch", "awenta_api"):
            spec = importlib.util.spec_from_file_location(
                f"awenta_ahr_synchro_pkg.{sub}", os.path.join(comp_dir, f"{sub}.py")
            )
            mod = importlib.util.module_from_spec(spec)
            sys.modules[f"awenta_ahr_synchro_pkg.{sub}"] = mod
            spec.loader.exec_module(mod)

        self.const = sys.modules["awenta_ahr_synchro_pkg.const"]
        self.button = sys.modules["awenta_ahr_synchro_pkg.button"]
        self.switch = sys.modules["awenta_ahr_synchro_pkg.switch"]
        self.awenta_api = sys.modules["awenta_ahr_synchro_pkg.awenta_api"]

    async def asyncTearDown(self):
        for key in list(sys.modules):
            if key not in self._saved_modules:
                del sys.modules[key]
        sys.modules.update(self._saved_modules)

    async def test_synchro_switch_created_only_in_cloud_mode_and_tracks_live_state(self):
        mac = "7C:87:CE:07:B7:B8"
        entry = types.SimpleNamespace(entry_id="e1")
        coord = types.SimpleNamespace(data={})

        # Cloud API -> switch.<unit>_synchro created even without external hygrostat sensor
        cloud_api = _FakeAPI(supports_synchro=True)
        hass = types.SimpleNamespace(
            data={self.const.DOMAIN: {"e1": {"api": cloud_api, "coordinator": coord, "hygrostat": {}}}}
        )
        added_switches = []
        await self.switch.async_setup_entry(hass, entry, added_switches.extend)
        self.assertEqual([e._attr_unique_id for e in added_switches], [f"{mac}_synchro"])

        synchro = added_switches[0]
        # Before first cloud report -> None (unknown)
        self.assertIsNone(synchro.is_on)
        self.assertEqual(synchro.extra_state_attributes, {})

        # Cloud report with sync_recuperation_adv = False
        coord.data[mac] = {
            "sync_recuperation_adv": False,
            "sync_recuperation_master": False,
            "master_slave_mode": True,
        }
        self.assertFalse(synchro.is_on)
        self.assertEqual(
            synchro.extra_state_attributes,
            {"master_slave_mode": True, "sync_recuperation_master": False},
        )

        # Turn on & verify command + reflected state
        await synchro.async_turn_on()
        coord.data[mac]["sync_recuperation_adv"] = True
        self.assertTrue(synchro.is_on)

        # Turn off & verify command
        await synchro.async_turn_off()
        self.assertEqual(
            cloud_api.sent,
            [
                (mac, {"act": "set_synchro_on"}),
                (mac, {"act": "set_synchro_off"}),
            ],
        )

        # Legacy synchro buttons must no longer be created
        added_buttons = []
        await self.button.async_setup_entry(hass, entry, added_buttons.extend)
        self.assertEqual([e._attr_unique_id for e in added_buttons], [f"{mac}_display", f"{mac}_filter_reset"])

        # Local API -> no synchro switch created
        local_api = _FakeAPI(supports_synchro=False)
        hass.data[self.const.DOMAIN]["e1"]["api"] = local_api
        added_local_switches = []
        await self.switch.async_setup_entry(hass, entry, added_local_switches.extend)
        self.assertEqual(added_local_switches, [])

    async def test_cloud_api_send_does_not_mutate_and_redacts_credentials_in_debug_log(self):
        api = self.awenta_api.AwentaAPI(None, "user@example.com", "secret")
        self.assertTrue(api.supports_synchro)
        api.id_socket = "SECRET_ID"
        api.key_socket = "SECRET_KEY"
        ws = _FakeWS()
        mac = "7C:87:CE:08:B4:50"
        api.ws[mac] = ws

        original = {"act": "set_synchro_off"}
        with self.assertLogs(self.awenta_api._LOGGER, level=logging.DEBUG) as logs:
            await api.send(mac, original)

        self.assertEqual(original, {"act": "set_synchro_off"})
        sent_obj = json.loads(ws.messages[0])
        self.assertEqual(
            sent_obj,
            {"act": "set_synchro_off", "id": "SECRET_ID", "key": "SECRET_KEY", "mac": mac},
        )
        joined_logs = "\n".join(logs.output)
        self.assertIn("set_synchro_off", joined_logs)
        self.assertNotIn("SECRET_ID", joined_logs)
        self.assertNotIn("SECRET_KEY", joined_logs)


if __name__ == "__main__":
    unittest.main()
