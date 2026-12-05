import logging

from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_DEVICES,
    CONF_HYGRO_HIGH_GEAR,
    CONF_HYGRO_HYSTERESIS,
    CONF_HYGRO_LOW_GEAR,
    CONF_HYGRO_SENSORS,
    CONF_MODE,
    CONF_PORT,
    DEFAULT_HYGRO_HIGH_GEAR,
    DEFAULT_HYGRO_HYSTERESIS,
    DEFAULT_HYGRO_LOW_GEAR,
    DEFAULT_PORT,
    DOMAIN,
    MODE_CLOUD,
    MODE_LOCAL,
    PLATFORMS,
)
from .awenta_api import AwentaAPI
from .coordinator import AwentaCoordinator
from .local_api import AwentaLocalAPI

_LOGGER = logging.getLogger(__name__)


def get_settings(entry):
    """(mode, port): options win over the data the entry was created with. Entries from v1.x are cloud entries."""

    mode = entry.options.get(CONF_MODE, entry.data.get(CONF_MODE, MODE_CLOUD))
    port = entry.options.get(CONF_PORT, entry.data.get(CONF_PORT, DEFAULT_PORT))

    return mode, port


def get_hygro_settings(entry):
    """Return custom hygrostat configuration stored in entry options."""

    sensors = dict(entry.options.get(CONF_HYGRO_SENSORS, {}))
    hysteresis = float(entry.options.get(CONF_HYGRO_HYSTERESIS, DEFAULT_HYGRO_HYSTERESIS))
    low_gear = int(entry.options.get(CONF_HYGRO_LOW_GEAR, DEFAULT_HYGRO_LOW_GEAR))
    high_gear = int(entry.options.get(CONF_HYGRO_HIGH_GEAR, DEFAULT_HYGRO_HIGH_GEAR))

    return sensors, hysteresis, low_gear, high_gear


def entry_snapshot(entry, devices=None):
    """Comparable snapshot of settings that require an integration reload when changed."""

    mode, port = get_settings(entry)
    dev_map = entry.data.get(CONF_DEVICES, {}) if devices is None else devices
    sensors, hysteresis, low_gear, high_gear = get_hygro_settings(entry)

    return (
        mode,
        port,
        tuple(sorted(dev_map.items())),
        tuple(sorted(sensors.items())),
        hysteresis,
        low_gear,
        high_gear,
    )


def _cleanup_orphaned_entities(hass, entry, supports_synchro):
    """Remove obsolete or unbound entities from the registry."""

    sensors, _, _, _ = get_hygro_settings(entry)
    ent_reg = er.async_get(hass)
    for entity_entry in list(er.async_entries_for_config_entry(ent_reg, entry.entry_id)):
        uid = entity_entry.unique_id or ""
        if uid.endswith("_synchro_on") or uid.endswith("_synchro_off"):
            ent_reg.async_remove(entity_entry.entity_id)
            continue
        if uid.endswith("_synchro") and not supports_synchro:
            ent_reg.async_remove(entity_entry.entity_id)
            continue
        if uid.endswith("_custom_hygrostat_target"):
            mac = uid[: -len("_custom_hygrostat_target")]
        elif uid.endswith("_custom_hygrostat"):
            mac = uid[: -len("_custom_hygrostat")]
        else:
            continue
        if not sensors.get(mac):
            ent_reg.async_remove(entity_entry.entity_id)


async def async_setup_entry(hass, entry):

    hass.data.setdefault(DOMAIN, {})

    mode, port = get_settings(entry)

    if mode == MODE_LOCAL:

        def on_new_device(mac, name):
            """A unit we have not seen before connected: remember it and reload so its entities get created."""
            devices = dict(entry.data.get(CONF_DEVICES, {}))
            devices[mac] = name
            stored = hass.data.get(DOMAIN, {}).get(entry.entry_id)
            if stored is not None:
                stored["snapshot"] = entry_snapshot(entry, devices)  # one explicit reload, not two
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_DEVICES: devices})
            hass.config_entries.async_schedule_reload(entry.entry_id)

        api = AwentaLocalAPI(
            hass,
            port,
            dict(entry.data.get(CONF_DEVICES, {})),
            hass.config.path(".storage"),
            on_new_device,
        )

        try:
            await api.start()
        except Exception as err:  # e.g. the port is already in use -> HA retries later
            await api.stop()
            raise ConfigEntryNotReady(f"Awenta unit server could not start on port {port}: {err}") from err

    else:

        if "email" not in entry.data or "password" not in entry.data:
            raise ConfigEntryError("Cloud mode needs an Awenta account; configure it or switch to local mode")

        api = AwentaAPI(hass, entry.data["email"], entry.data["password"])

        try:
            await api.start()
        except Exception as err:  # cloud unreachable, wrong login or unexpected answer -> HA retries later
            await api.stop()
            raise ConfigEntryNotReady(f"Awenta cloud not available: {err}") from err

    coordinator = AwentaCoordinator(hass, api)

    hass.data[DOMAIN][entry.entry_id] = {
        "api": api,
        "coordinator": coordinator,
        "snapshot": entry_snapshot(entry),
        "hygrostat": {},
    }

    if mode == MODE_CLOUD:
        # Remember the unit names so local mode can keep the same entity names after switching.
        names = {device["mac"]: device["name"] for device in api.devices}
        if names and names != entry.data.get(CONF_DEVICES):
            data = {**entry.data, CONF_DEVICES: names}
            hass.data[DOMAIN][entry.entry_id]["snapshot"] = entry_snapshot(entry, names)
            hass.config_entries.async_update_entry(entry, data=data)

    _cleanup_orphaned_entities(hass, entry, bool(getattr(api, "supports_synchro", False)))

    entry.async_on_unload(entry.add_update_listener(_entry_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def _entry_updated(hass, entry):
    """Reload when the connection mode, port, unit names or hygrostat settings changed."""

    stored = hass.data.get(DOMAIN, {}).get(entry.entry_id)

    if stored is None or stored["snapshot"] == entry_snapshot(entry):
        return

    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):

    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, PLATFORMS
    )

    if unload_ok:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        await data["api"].stop()

    return unload_ok
