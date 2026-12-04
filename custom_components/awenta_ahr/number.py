from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import PERCENTAGE

from . import get_hygro_settings
from .const import DEFAULT_HYGRO_TARGET, DOMAIN
from .entity import AwentaEntity


async def async_setup_entry(hass, entry, async_add_entities):

    data = hass.data[DOMAIN][entry.entry_id]
    api = data["api"]
    coordinator = data["coordinator"]
    hygro_store = data["hygrostat"]

    sensors, _, _, _ = get_hygro_settings(entry)

    entities = []
    for device in api.devices:
        mac = device["mac"]
        if not sensors.get(mac):
            continue

        runtime = hygro_store.setdefault(mac, {"target": DEFAULT_HYGRO_TARGET, "switch": None})
        entities.append(
            AwentaCustomHygrostatTarget(coordinator, api, mac, device["name"], runtime)
        )

    async_add_entities(entities)


class AwentaCustomHygrostatTarget(AwentaEntity, RestoreNumber):
    """Target humidity (%) for the custom software hygrostat."""

    _attr_icon = "mdi:water-percent"
    _attr_native_min_value = 30.0
    _attr_native_max_value = 90.0
    _attr_native_step = 1.0
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator, api, mac, name, runtime):
        super().__init__(coordinator, api, mac, name)

        self._attr_name = f"{name} Custom hygrostat target"
        self._attr_unique_id = f"{mac}_custom_hygrostat_target"
        self._runtime = runtime
        self._value = float(runtime.get("target", DEFAULT_HYGRO_TARGET))

    @property
    def available(self):
        # Software configuration entity: keep editable even while the unit is offline.
        return True

    @property
    def native_value(self):
        return self._value

    async def async_added_to_hass(self):
        await super().async_added_to_hass()

        last_number_data = await self.async_get_last_number_data()
        if last_number_data is not None and last_number_data.native_value is not None:
            restored = float(last_number_data.native_value)
            if self._attr_native_min_value <= restored <= self._attr_native_max_value:
                self._value = restored

        self._runtime["target"] = self._value
        switch = self._runtime.get("switch")
        if switch is not None:
            switch.set_target(self._value)

    async def async_set_native_value(self, value):
        self._value = float(value)
        self._runtime["target"] = self._value
        switch = self._runtime.get("switch")
        if switch is not None:
            switch.set_target(self._value)
        self.async_write_ha_state()
