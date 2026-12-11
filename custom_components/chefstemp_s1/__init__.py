"""ChefsTemp ProTemp S1: grill and probe temperatures in Home Assistant.

Not affiliated with or endorsed by ChefsTemp. See the README for how the
integration reaches the device and what it sends to the vendor's server.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant

from .const import CONF_BLE_ADDRESS, CONF_MODE, CONF_UNIT, DOMAIN, MODE_CLOUD, UNIT_C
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
    merged = await _async_merge_duplicate(hass, entry)
    if merged:
        return True
    hub = S1Hub(hass, entry)
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hub.start()
    return True


def _is_ble_only(entry: ConfigEntry) -> bool:
    """A Bluetooth-only entry: no Wi-Fi side at all."""
    return CONF_BLE_ADDRESS in entry.data and CONF_HOST not in entry.data


def _is_wifi(entry: ConfigEntry) -> bool:
    return CONF_HOST in entry.data


async def _async_merge_duplicate(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Merge a duplicate instance of the same S1 into the other one.

    The S1 is discovered twice: once over Wi-Fi (DHCP) and once over
    Bluetooth. The two discovery paths carry no shared identifier, so the
    merge happens here, at setup time: when one entry is Bluetooth-only and
    another entry has a Wi-Fi side, the Bluetooth address moves onto the
    Wi-Fi entry and the Bluetooth-only entry is removed. Mode and unit are
    the user's choice and may differ between the two popups; the Wi-Fi entry
    keeps its own. Only ever merges into the Wi-Fi entry, never the other way.
    """
    if not _is_ble_only(entry):
        return False
    other = next(
        (
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.entry_id != entry.entry_id and _is_wifi(e)
        ),
        None,
    )
    if other is None:
        return False
    other_ble = other.data.get(CONF_BLE_ADDRESS)
    if other_ble is not None and other_ble != entry.data[CONF_BLE_ADDRESS]:
        return False  # the Wi-Fi entry already knows a different Bluetooth base
    hass.config_entries.async_update_entry(other, data={**other.data, CONF_BLE_ADDRESS: entry.data[CONF_BLE_ADDRESS]})
    await hass.config_entries.async_remove(entry.entry_id)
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
