import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import entry_snapshot, get_hygro_settings, get_settings
from .const import (
    CONF_DEVICES,
    CONF_HYGRO_HIGH_GEAR,
    CONF_HYGRO_HYSTERESIS,
    CONF_HYGRO_LOW_GEAR,
    CONF_HYGRO_SENSORS,
    CONF_MODE,
    CONF_PORT,
    DEFAULT_PORT,
    DOMAIN,
    MODE_CLOUD,
    MODE_LOCAL,
)


CLOUD_SCHEMA = vol.Schema(
    {
        vol.Required("email"): str,
        vol.Required("password"): str,
    }
)

LOCAL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
    }
)


def _base_options(entry):
    """Build a complete options dict from current entry settings so partial steps never drop fields."""
    mode, port = get_settings(entry)
    sensors, hysteresis, low_gear, high_gear = get_hygro_settings(entry)
    return {
        CONF_MODE: mode,
        CONF_PORT: port,
        CONF_HYGRO_SENSORS: dict(sensors),
        CONF_HYGRO_HYSTERESIS: hysteresis,
        CONF_HYGRO_LOW_GEAR: low_gear,
        CONF_HYGRO_HIGH_GEAR: high_gear,
    }


class AwentaConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):

    async def async_step_user(self, user_input=None):

        return self.async_show_menu(step_id="user", menu_options=[MODE_LOCAL, MODE_CLOUD])

    async def async_step_local(self, user_input=None):

        if user_input is not None:

            await self.async_set_unique_id(MODE_LOCAL)
            self._abort_if_unique_id_configured()

            return self.async_create_entry(
                title="Awenta HRV (local)",
                data={CONF_MODE: MODE_LOCAL, CONF_PORT: user_input[CONF_PORT], CONF_DEVICES: {}},
            )

        return self.async_show_form(step_id="local", data_schema=LOCAL_SCHEMA)

    async def async_step_cloud(self, user_input=None):

        if user_input is not None:

            await self.async_set_unique_id(user_input["email"])
            self._abort_if_unique_id_configured()

            return self.async_create_entry(
                title="Awenta HRV",
                data={CONF_MODE: MODE_CLOUD, **user_input},
            )

        return self.async_show_form(step_id="cloud", data_schema=CLOUD_SCHEMA)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):

        return AwentaOptionsFlow()


class AwentaOptionsFlow(config_entries.OptionsFlow):
    """Configure connection/hygrostat defaults and per-unit names & external humidity sensors."""

    def __init__(self):
        self._selected_mac = None

    async def async_step_init(self, user_input=None):

        devices = self.config_entry.data.get(CONF_DEVICES, {})
        if not devices:
            return await self.async_step_connection()

        return self.async_show_menu(
            step_id="init",
            menu_options=["connection", "select_unit"],
        )

    async def async_step_connection(self, user_input=None):

        entry = self.config_entry
        current = _base_options(entry)
        errors = {}

        if user_input is not None:
            low_gear = int(user_input[CONF_HYGRO_LOW_GEAR])
            high_gear = int(user_input[CONF_HYGRO_HIGH_GEAR])

            if user_input[CONF_MODE] == MODE_CLOUD and "email" not in entry.data:
                errors[CONF_MODE] = "cloud_needs_account"
            elif low_gear >= high_gear:
                errors[CONF_HYGRO_HIGH_GEAR] = "invalid_gear_range"
            else:
                updated = {
                    **current,
                    CONF_MODE: user_input[CONF_MODE],
                    CONF_PORT: int(user_input[CONF_PORT]),
                    CONF_HYGRO_HYSTERESIS: float(user_input[CONF_HYGRO_HYSTERESIS]),
                    CONF_HYGRO_LOW_GEAR: low_gear,
                    CONF_HYGRO_HIGH_GEAR: high_gear,
                }
                return self.async_create_entry(title="", data=updated)

        schema = vol.Schema(
            {
                vol.Required(CONF_MODE, default=current[CONF_MODE]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[MODE_LOCAL, MODE_CLOUD],
                        translation_key="mode",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(CONF_PORT, default=current[CONF_PORT]): vol.All(
                    vol.Coerce(int), vol.Range(min=1024, max=65535)
                ),
                vol.Required(
                    CONF_HYGRO_HYSTERESIS, default=current[CONF_HYGRO_HYSTERESIS]
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.5,
                        max=15.0,
                        step=0.5,
                        unit_of_measurement="%",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_HYGRO_LOW_GEAR, default=str(current[CONF_HYGRO_LOW_GEAR])
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["0", "1", "2"],
                        translation_key="hygro_low_gear",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_HYGRO_HIGH_GEAR, default=str(current[CONF_HYGRO_HIGH_GEAR])
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["2", "3"],
                        translation_key="hygro_high_gear",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )

        return self.async_show_form(step_id="connection", data_schema=schema, errors=errors)

    async def async_step_select_unit(self, user_input=None):

        devices = self.config_entry.data.get(CONF_DEVICES, {})
        if not devices:
            return await self.async_step_connection()

        if len(devices) == 1:
            self._selected_mac = next(iter(devices))
            return await self.async_step_unit_settings()

        if user_input is not None:
            self._selected_mac = user_input["unit_mac"]
            return await self.async_step_unit_settings()

        options = [
            selector.SelectOptionDict(value=mac, label=f"{name} ({mac})")
            for mac, name in devices.items()
        ]
        schema = vol.Schema(
            {
                vol.Required("unit_mac"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(step_id="select_unit", data_schema=schema)

    async def async_step_unit_settings(self, user_input=None):

        entry = self.config_entry
        devices = dict(entry.data.get(CONF_DEVICES, {}))
        mac = self._selected_mac
        if not mac or mac not in devices:
            return await self.async_step_init()

        current_name = devices[mac]
        current_options = _base_options(entry)
        sensors = dict(current_options[CONF_HYGRO_SENSORS])

        if user_input is not None:
            new_name = user_input.get("unit_name", "").strip() or current_name
            new_sensor = user_input.get("hygro_sensor") or ""

            if new_sensor:
                sensors[mac] = new_sensor
            else:
                sensors.pop(mac, None)

            new_options = {**current_options, CONF_HYGRO_SENSORS: sensors}
            options_changed = new_options != dict(entry.options)

            if new_name != current_name:
                new_devices = {**devices, mac: new_name}
                if options_changed:
                    # Suppress the intermediate reload so only the options save reloads once.
                    stored = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
                    if stored is not None:
                        stored["snapshot"] = entry_snapshot(entry, new_devices)
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_DEVICES: new_devices}
                )

            return self.async_create_entry(title="", data=new_options)

        humidity_selector = selector.EntitySelector(
            selector.EntitySelectorConfig(domain="sensor", device_class="humidity")
        )
        existing_sensor = sensors.get(mac)
        schema_dict = {
            vol.Required("unit_name", default=current_name): str,
        }
        if existing_sensor:
            schema_dict[
                vol.Optional("hygro_sensor", description={"suggested_value": existing_sensor})
            ] = humidity_selector
        else:
            schema_dict[vol.Optional("hygro_sensor")] = humidity_selector

        return self.async_show_form(
            step_id="unit_settings",
            data_schema=vol.Schema(schema_dict),
            description_placeholders={"name": current_name, "mac": mac},
        )
