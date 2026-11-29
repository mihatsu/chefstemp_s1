"""Shared entity base."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .hub import S1Hub, signal_name


class S1Entity(Entity):
    """Updates whenever the hub says something may have changed."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: S1Hub, key: str) -> None:
        self._hub = hub
        self._attr_unique_id = f"{hub.mac}_{key}"
        connections = {(CONNECTION_NETWORK_MAC, format_mac(hub.mac))} if hub.has_cloud else set()
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, hub.mac)},
            connections=connections,
            manufacturer="ChefsTemp",
            model="ProTemp S1",
            name="ChefsTemp ProTemp S1",
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal_name(self._hub.entry.entry_id), self.async_write_ha_state)
        )
