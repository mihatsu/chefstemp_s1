"""Connectivity sensor: is the S1 on and sending?"""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import S1ConfigEntry
from .entity import S1Entity
from .hub import S1Hub


async def async_setup_entry(
    hass: HomeAssistant, entry: S1ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Create the connectivity sensor."""
    async_add_entities([S1Online(entry.runtime_data)])


class S1Online(S1Entity, BinarySensorEntity):
    """On while the S1 is connected and sending data. Always available."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "online"

    def __init__(self, hub: S1Hub) -> None:
        super().__init__(hub, "online")

    @property
    def is_on(self) -> bool:
        return self._hub.online
