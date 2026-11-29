"""Diagnostics must not reveal who or where the user is."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry

from custom_components.chefstemp_s1.link import LinkState

from .common import ACCOUNT, HOST, MAC, PASSWORD, FakeSession, make_entry, wait_until


async def test_diagnostics_are_redacted(hass: HomeAssistant, hass_client, ble_env) -> None:
    FakeSession.reset()
    entry = make_entry()
    entry.add_to_hass(hass)
    with patch("custom_components.chefstemp_s1.hub.PahoSession", FakeSession), patch(
        "custom_components.chefstemp_s1.hub.async_ping", AsyncMock(return_value=True)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await wait_until(lambda: entry.runtime_data.cloud_link.state is LinkState.ONLINE)
        diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)
        await hass.config_entries.async_unload(entry.entry_id)

    dump = json.dumps(diagnostics)
    for secret in (ACCOUNT, PASSWORD, MAC, HOST):
        assert secret not in dump
    assert diagnostics["status"]["cloud_link"]["state"] == "online"
