"""Diagnostics with every identifying value removed."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import S1ConfigEntry
from .const import CONF_BLE_ADDRESS, CONF_MAC

TO_REDACT = {CONF_HOST, CONF_MAC, CONF_BLE_ADDRESS, CONF_USERNAME, CONF_PASSWORD, "unique_id", "title"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: S1ConfigEntry) -> dict[str, Any]:
    """Return redacted diagnostics."""
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "status": entry.runtime_data.diagnostics(),
    }
