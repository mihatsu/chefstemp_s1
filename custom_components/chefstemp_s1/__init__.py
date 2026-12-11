"""ChefsTemp ProTemp S1: grill and probe temperatures in Home Assistant.

Not affiliated with or endorsed by ChefsTemp. See the README for how the
integration reaches the device and what it sends to the vendor's server.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_MODE, CONF_UNIT, MODE_CLOUD, UNIT_C
from .hub import S1Hub

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.NUMBER,
]

type S1ConfigEntry = ConfigEntry[S1Hub]


async def async_setup_entry(hass: HomeAssistant, entry: S1ConfigEntry) -> bool:
    """Set up one S1. Nothing is sent to the server until the S1 is seen locally."""
    hub = S1Hub(hass, entry)
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hub.start()
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Version 1 entries were cloud-only and had no unit setting.

    Version 2 stored the unit as "C"/"F"; version 3 stores it lowercase.
    """
    if entry.version == 1:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_MODE: MODE_CLOUD, CONF_UNIT: UNIT_C}, version=2
        )
    if entry.version == 2:
        data = {**entry.data, CONF_UNIT: str(entry.data.get(CONF_UNIT, UNIT_C)).lower()}
        hass.config_entries.async_update_entry(entry, data=data, version=3)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: S1ConfigEntry) -> bool:
    """Unload: close the connection first, then the entities."""
    await entry.runtime_data.stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
