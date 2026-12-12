"""Entities, availability and the presence gate, inside Home Assistant."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from homeassistant.const import CONF_HOST
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chefstemp_s1.__init__ import _async_merge_duplicate
from custom_components.chefstemp_s1.const import (
    CONF_BLE_ADDRESS,
    DOMAIN,
    FRESH_FOR_SECONDS,
    MODE_HYBRID,
    MODE_LOCAL,
)
from custom_components.chefstemp_s1.link import LinkState

from .common import GRILL_70F, MAC, BLE_ADDRESS, SENSOR_23_0, FakeSession, make_entry, wait_until


pytestmark = pytest.mark.usefixtures("ble_env")


@pytest.fixture(autouse=True)
def fake_session():
    FakeSession.reset()
    with patch("custom_components.chefstemp_s1.hub.PahoSession", FakeSession):
        yield FakeSession


def entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{MAC}_{key}")
    assert found, f"{platform} {key} not registered"
    return found


async def setup(hass: HomeAssistant, *, present: bool):
    entry = make_entry()
    entry.add_to_hass(hass)
    patcher = patch("custom_components.chefstemp_s1.hub.async_ping", AsyncMock(return_value=present))
    patcher.start()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, patcher


async def test_nothing_reaches_the_server_while_the_base_is_absent(hass: HomeAssistant, fake_session) -> None:
    entry, patcher = await setup(hass, present=False)
    try:
        await hass.async_block_till_done()
        assert fake_session.instances == []
        assert entry.runtime_data.cloud_link.state is LinkState.IDLE
        assert hass.states.get(entity_id(hass, "sensor", "grill")).state == "unavailable"
        assert hass.states.get(entity_id(hass, "binary_sensor", "online")).state == "off"
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        patcher.stop()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_connects_with_own_topic_and_publishes_readings(hass: HomeAssistant, fake_session) -> None:
    entry, patcher = await setup(hass, present=True)
    try:
        await wait_until(lambda: entry.runtime_data.cloud_link.state is LinkState.ONLINE)
        session = fake_session.instances[0]
        assert session.topic == MAC  # only its own device topic
        assert session.username == "HA_example"

        session.on_payload(GRILL_70F + SENSOR_23_0)
        await hass.async_block_till_done()

        grill = hass.states.get(entity_id(hass, "sensor", "grill"))
        sensor = hass.states.get(entity_id(hass, "sensor", "sensor_1"))
        assert grill.state == "21.1" and grill.attributes["unit_of_measurement"] == "°C"
        assert sensor.state == "23.0"
        assert hass.states.get(entity_id(hass, "binary_sensor", "online")).state == "on"
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        patcher.stop()


async def test_unplugged_sensor_stays_unavailable_while_grill_works(hass: HomeAssistant, fake_session) -> None:
    entry, patcher = await setup(hass, present=True)
    try:
        await wait_until(lambda: entry.runtime_data.cloud_link.state is LinkState.ONLINE)
        fake_session.instances[0].on_payload(GRILL_70F)  # no 0x20 frame: sensor 1 is not plugged in
        await hass.async_block_till_done()
        assert hass.states.get(entity_id(hass, "sensor", "grill")).state == "21.1"
        assert hass.states.get(entity_id(hass, "sensor", "sensor_1")).state == "unavailable"
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        patcher.stop()


async def test_duplicate_deliveries_are_ignored(hass: HomeAssistant, fake_session) -> None:
    entry, patcher = await setup(hass, present=True)
    try:
        await wait_until(lambda: entry.runtime_data.cloud_link.state is LinkState.ONLINE)
        hub = entry.runtime_data
        writes: list[int] = []
        original = hub._notify
        hub._notify = lambda: (writes.append(1), original())[1]
        for _ in range(2):  # the broker delivers every message twice
            fake_session.instances[0].on_payload(GRILL_70F)
        await hass.async_block_till_done()
        assert len(writes) == 1
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        patcher.stop()


async def test_readings_expire_when_the_base_goes_quiet(hass: HomeAssistant, fake_session) -> None:
    entry, patcher = await setup(hass, present=True)
    try:
        await wait_until(lambda: entry.runtime_data.cloud_link.state is LinkState.ONLINE)
        hub = entry.runtime_data
        fake_session.instances[0].on_payload(GRILL_70F)
        await hass.async_block_till_done()
        assert hub.is_fresh(__import__("custom_components.chefstemp_s1.protocol", fromlist=["Kind"]).Kind.GRILL)

        now = hub._clock()
        hub._clock = lambda: now + FRESH_FOR_SECONDS + 1  # time passes with no frames
        hub._notify()
        await hass.async_block_till_done()
        assert hass.states.get(entity_id(hass, "sensor", "grill")).state == "unavailable"
        assert hass.states.get(entity_id(hass, "binary_sensor", "online")).state == "off"
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        patcher.stop()


async def test_refused_login_starts_reauth_and_stops_trying(hass: HomeAssistant, fake_session) -> None:
    fake_session.behaviour = "auth"
    entry, patcher = await setup(hass, present=True)
    try:
        await wait_until(lambda: entry.runtime_data.cloud_link.state is LinkState.AUTH_FAILED)
        await hass.async_block_till_done()
        flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        assert [f["context"]["source"] for f in flows] == ["reauth"]
        assert len(fake_session.instances) == 1
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        patcher.stop()


async def test_unload_closes_the_connection(hass: HomeAssistant, fake_session) -> None:
    entry, patcher = await setup(hass, present=True)
    await wait_until(lambda: entry.runtime_data.cloud_link.state is LinkState.ONLINE)
    session = fake_session.instances[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    patcher.stop()
    assert session.closed


async def test_bluetooth_only_entry_merges_into_the_wifi_entry(hass: HomeAssistant) -> None:
    wifi = make_entry()  # Cloud mode: has a Wi-Fi side
    ble = make_entry(mode=MODE_LOCAL)  # Bluetooth only: no host
    wifi.add_to_hass(hass)
    ble.add_to_hass(hass)
    assert CONF_BLE_ADDRESS not in wifi.data
    assert await _async_merge_duplicate(hass, ble)
    assert hass.config_entries.async_get_entry(wifi.entry_id).data[CONF_BLE_ADDRESS] == BLE_ADDRESS
    assert hass.config_entries.async_get_entry(ble.entry_id) is None


async def test_merge_skipped_when_the_wifi_entry_knows_another_base(hass: HomeAssistant) -> None:
    wifi = make_entry(mode=MODE_HYBRID)  # already has a different Bluetooth base
    wifi.add_to_hass(hass)
    hass.config_entries.async_update_entry(wifi, data={**wifi.data, CONF_BLE_ADDRESS: "11:22:33:44:55:66"})
    ble = make_entry(mode=MODE_LOCAL)
    ble.add_to_hass(hass)
    assert not await _async_merge_duplicate(hass, ble)
    assert hass.config_entries.async_get_entry(wifi.entry_id).data[CONF_BLE_ADDRESS] == "11:22:33:44:55:66"
    assert hass.config_entries.async_get_entry(ble.entry_id) is not None


async def test_no_merge_without_a_wifi_entry(hass: HomeAssistant) -> None:
    ble = make_entry(mode=MODE_LOCAL)
    ble.add_to_hass(hass)
    assert not await _async_merge_duplicate(hass, ble)
    assert hass.config_entries.async_get_entry(ble.entry_id) is not None
