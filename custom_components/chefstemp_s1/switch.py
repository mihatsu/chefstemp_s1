"""Fan power switch and the "Bluetooth connection" switch."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_OFF, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import S1ConfigEntry
from .entity import S1Entity
from .hub import S1Hub


async def async_setup_entry(
    hass: HomeAssistant, entry: S1ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    hub = entry.runtime_data
    if hub.has_ble:
        async_add_entities([S1FanSwitch(hub), S1BluetoothSwitch(hub)])


class S1FanSwitch(S1Entity, SwitchEntity):
    """Starts the fan with the current settings, or stops it. Only ever user-driven."""

    _attr_translation_key = "fan"

    def __init__(self, hub: S1Hub) -> None:
        super().__init__(hub, "fan")

    @property
    def available(self) -> bool:
        return self._hub.ble_connected

    @property
    def is_on(self) -> bool | None:
        # Unknown (None) until the base has confirmed something: we never assume "off".
        state = self._hub.fan_state
        return None if state is None else state.running

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._hub.fan_state
        if state is None:
            return {}
        return {"mode": state.mode.name.lower(), "seconds": state.seconds, "target_c": state.target_c, "strength": state.strength.name.lower()}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._hub.async_fan_start()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.async_fan_stop()


class S1BluetoothSwitch(S1Entity, SwitchEntity, RestoreEntity):
    """Off = Home Assistant lets go of the base, so the phone app can connect."""

    _attr_translation_key = "bluetooth_connection"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hub: S1Hub) -> None:
        super().__init__(hub, "bluetooth_connection")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state == STATE_OFF:
            await self._hub.async_set_ble_enabled(False)

    @property
    def is_on(self) -> bool:
        return self._hub.ble_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._hub.async_set_ble_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.async_set_ble_enabled(False)
