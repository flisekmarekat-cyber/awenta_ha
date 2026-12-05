import asyncio
import logging
import time

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from . import get_hygro_settings
from .const import DEFAULT_HYGRO_TARGET, DOMAIN
from .entity import AwentaEntity
from .hygrostat import (
    HygrostatController,
    STATE_BOOST,
    STATE_DISABLED,
    STATE_NORMAL,
    STATE_WAITING,
)

_LOGGER = logging.getLogger(__name__)

POWER_ON_SETTLE_DELAY = 0.35
ERROR_RETRY_COOLDOWN = 15.0


class _HygrostatExtraStoredData(ExtraStoredData):
    """Persist enabled flag and active hysteresis state across Home Assistant restarts."""

    def __init__(self, enabled, last_active_mode):
        self.enabled = bool(enabled)
        self.last_active_mode = last_active_mode if last_active_mode in (STATE_NORMAL, STATE_BOOST) else None

    def as_dict(self):
        return {
            "enabled": self.enabled,
            "last_active_mode": self.last_active_mode,
        }

    @classmethod
    def from_dict(cls, restored):
        if not isinstance(restored, dict) or "enabled" not in restored:
            return None
        return cls(restored["enabled"], restored.get("last_active_mode"))


async def async_setup_entry(hass, entry, async_add_entities):

    data = hass.data[DOMAIN][entry.entry_id]
    api = data["api"]
    coordinator = data["coordinator"]
    hygro_store = data["hygrostat"]
    supports_synchro = bool(getattr(api, "supports_synchro", False))

    sensors, hysteresis, low_gear, high_gear = get_hygro_settings(entry)

    entities = []
    for device in api.devices:
        mac = device["mac"]
        name = device["name"]

        if supports_synchro:
            entities.append(AwentaSynchroSwitch(coordinator, api, mac, name))

        sensor_entity_id = sensors.get(mac)
        if not sensor_entity_id:
            continue

        runtime = hygro_store.setdefault(mac, {"target": DEFAULT_HYGRO_TARGET, "switch": None})
        entity = AwentaCustomHygrostatSwitch(
            coordinator,
            api,
            mac,
            name,
            sensor_entity_id,
            hysteresis,
            low_gear,
            high_gear,
            runtime,
        )
        runtime["switch"] = entity
        entities.append(entity)

    async_add_entities(entities)


class AwentaSynchroSwitch(AwentaEntity, SwitchEntity):
    """Master/slave synchronization switch with live feedback (Cloud mode only)."""

    _attr_icon = "mdi:sync"

    def __init__(self, coordinator, api, mac, name):
        super().__init__(coordinator, api, mac, name)

        self._attr_name = f"{name} Synchro"
        self._attr_unique_id = f"{mac}_synchro"

    @property
    def _data(self):
        return self.coordinator.data.get(self.mac, {})

    @property
    def is_on(self):
        data = self._data
        if "sync_recuperation_adv" not in data:
            return None
        return bool(data["sync_recuperation_adv"])

    @property
    def extra_state_attributes(self):
        data = self._data
        attrs = {}
        if "master_slave_mode" in data:
            attrs["master_slave_mode"] = bool(data["master_slave_mode"])
        if "sync_recuperation_master" in data:
            attrs["sync_recuperation_master"] = bool(data["sync_recuperation_master"])
        return attrs

    async def async_turn_on(self, **kwargs):
        await self.api.send(self.mac, {"act": "set_synchro_on"})

    async def async_turn_off(self, **kwargs):
        await self.api.send(self.mac, {"act": "set_synchro_off"})


class AwentaCustomHygrostatSwitch(AwentaEntity, SwitchEntity, RestoreEntity):
    """Software hygrostat driven by a user-selected Home Assistant humidity sensor."""

    _attr_icon = "mdi:water-percent-alert"

    def __init__(
        self,
        coordinator,
        api,
        mac,
        name,
        sensor_entity_id,
        hysteresis,
        low_gear,
        high_gear,
        runtime,
    ):
        super().__init__(coordinator, api, mac, name)

        self._attr_name = f"{name} Custom hygrostat"
        self._attr_unique_id = f"{mac}_custom_hygrostat"

        self._sensor_entity_id = sensor_entity_id
        self._runtime = runtime
        self._controller = HygrostatController(
            target=runtime.get("target", DEFAULT_HYGRO_TARGET),
            hysteresis=hysteresis,
            low_gear=low_gear,
            high_gear=high_gear,
        )
        self._enabled = False
        self._mode = STATE_DISABLED
        self._last_active_mode = None
        self._applied_mode = None
        self._last_humidity = None
        self._unsub_sensor = None
        self._was_online = False
        self._pending_apply = False
        self._last_error_ts = 0.0
        self._eval_lock = asyncio.Lock()

    @property
    def available(self):
        # Software control lives in HA: keep it editable even while the unit is reconnecting.
        return True

    @property
    def is_on(self):
        return self._enabled

    @property
    def extra_restore_state_data(self):
        return _HygrostatExtraStoredData(self._enabled, self._last_active_mode)

    @property
    def extra_state_attributes(self):
        return {
            "source_sensor": self._sensor_entity_id,
            "current_humidity": self._last_humidity,
            "target_humidity": self._controller.target,
            "hysteresis": self._controller.hysteresis,
            "low_gear": "off" if self._controller.low_gear == 0 else self._controller.low_gear,
            "high_gear": self._controller.high_gear,
            "hygrostat_state": self._mode if self._enabled else STATE_DISABLED,
            "unit_online": self.api.online(self.mac),
            "pending_apply": self._pending_apply,
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()

        self._controller.target = float(self._runtime.get("target", DEFAULT_HYGRO_TARGET))

        extra_data = await self.async_get_last_extra_data()
        restored = _HygrostatExtraStoredData.from_dict(extra_data.as_dict()) if extra_data is not None else None
        if restored is not None:
            self._enabled = restored.enabled
            self._last_active_mode = restored.last_active_mode
        else:
            last_state = await self.async_get_last_state()
            if last_state is not None and last_state.state == "on":
                self._enabled = True

        self._was_online = self.api.online(self.mac)

        self._unsub_sensor = async_track_state_change_event(
            self.hass,
            [self._sensor_entity_id],
            self._on_sensor_event,
        )

        self.api.register_status_listener(self._on_status_change)

        if self._enabled:
            self._mode = self._last_active_mode or STATE_WAITING
            self._pending_apply = True
            self.hass.async_create_task(self.async_evaluate(force=True))

    async def async_will_remove_from_hass(self):
        if self._unsub_sensor is not None:
            self._unsub_sensor()
            self._unsub_sensor = None
        if self._on_status_change in getattr(self.api, "status_listeners", []):
            self.api.status_listeners.remove(self._on_status_change)
        if self._runtime.get("switch") is self:
            self._runtime["switch"] = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coordinator_update(self):
        if (
            self._pending_apply
            and self._enabled
            and self.mac in self.coordinator.data
            and (time.monotonic() - self._last_error_ts) >= ERROR_RETRY_COOLDOWN
        ):
            self.hass.async_create_task(self.async_evaluate(force=True))
        super()._handle_coordinator_update()

    async def async_turn_on(self, **kwargs):
        self._enabled = True
        self._applied_mode = None
        self._pending_apply = True
        self._last_error_ts = 0.0
        await self.async_evaluate(force=True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        async with self._eval_lock:
            self._enabled = False
            self._pending_apply = False
            self._last_active_mode = None
            self._applied_mode = None
            self._mode = STATE_DISABLED
        self.async_write_ha_state()

    def set_target(self, target):
        """Called by the companion number entity when the user adjusts or restores the target humidity."""
        new_target = float(target)
        if new_target == self._controller.target:
            return
        self._controller.target = new_target
        if self.hass is None or self.entity_id is None:
            return
        if self._enabled:
            self._last_error_ts = 0.0
            self.hass.async_create_task(self.async_evaluate(force=True))
        else:
            self.async_write_ha_state()

    @callback
    def _on_sensor_event(self, event):
        if self._enabled and self.hass is not None:
            self.hass.async_create_task(self.async_evaluate(force=False))

    @callback
    def _on_status_change(self):
        if self.hass is None:
            return
        now_online = self.api.online(self.mac)
        came_online = now_online and not self._was_online
        self._was_online = now_online
        if came_online and self._enabled:
            self._last_error_ts = 0.0
            self._pending_apply = True
            self.hass.async_create_task(self.async_evaluate(force=True))
        else:
            self.async_write_ha_state()

    def _read_sensor_humidity(self):
        state = self.hass.states.get(self._sensor_entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
            return None
        try:
            return float(state.state)
        except (TypeError, ValueError):
            return None

    async def async_evaluate(self, force=False):
        async with self._eval_lock:
            if not self._enabled or self.hass is None:
                self._mode = STATE_DISABLED
                return

            humidity = self._read_sensor_humidity()
            self._last_humidity = humidity
            new_mode = self._controller.evaluate(humidity, self._last_active_mode)
            self._mode = new_mode

            if new_mode == STATE_WAITING:
                # Keep self._last_active_mode untouched so hysteresis survives brief sensor dropouts.
                self.async_write_ha_state()
                return

            if not self.api.online(self.mac) or self.mac not in self.coordinator.data:
                self._pending_apply = True
                self.async_write_ha_state()
                return

            needs_send = force or self._pending_apply or (new_mode != self._applied_mode)
            if needs_send:
                unit_state = self.coordinator.data.get(self.mac, {})
                commands = self._controller.commands_for_mode(new_mode, unit_state)
                sent_ok = True
                for idx, cmd in enumerate(commands):
                    try:
                        await self.api.send(self.mac, cmd)
                    except HomeAssistantError as err:
                        _LOGGER.warning(
                            "Custom hygrostat for %s failed to send %s: %s",
                            self.device_name,
                            cmd,
                            err,
                        )
                        sent_ok = False
                        self._pending_apply = True
                        self._last_error_ts = time.monotonic()
                        break
                    if cmd.get("act") == "send_power_on" and idx + 1 < len(commands):
                        await asyncio.sleep(POWER_ON_SETTLE_DELAY)

                if sent_ok:
                    self._last_active_mode = new_mode
                    self._applied_mode = new_mode
                    self._pending_apply = False
                    self._last_error_ts = 0.0
            else:
                self._last_active_mode = new_mode

            self.async_write_ha_state()
