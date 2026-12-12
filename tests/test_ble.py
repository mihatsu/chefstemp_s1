"""Bluetooth (Local and Hybrid): link rules, fan control, switches, units."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.chefstemp_s1.const import DOMAIN, MODE_CLOUD, MODE_HYBRID, MODE_LOCAL
from custom_components.chefstemp_s1.link import LinkState
from custom_components.chefstemp_s1.protocol import FanMode, FanStrength, build_fan_command

from .common import BLE_ID, GRILL_70F, MAC, SENSOR_23_0, FakeBleSession, FakeSession, make_entry, wait_until

pytestmark = pytest.mark.usefixtures("ble_env")


@pytest.fixture(autouse=True)
def fakes():
    FakeBleSession.reset()
    FakeSession.reset()
    with (
        patch("custom_components.chefstemp_s1.hub.BleSession", FakeBleSession),
        patch("custom_components.chefstemp_s1.hub.PahoSession", FakeSession),
    ):
        yield


async def setup(hass: HomeAssistant, mode: str, *, unit: str = "c", cloud_present: bool = False):
    entry = make_entry(mode, unit)
    entry.add_to_hass(hass)
    patcher = patch("custom_components.chefstemp_s1.hub.async_ping", AsyncMock(return_value=cloud_present))
    patcher.start()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, patcher


async def teardown(hass: HomeAssistant, entry, patcher) -> None:
    await hass.config_entries.async_unload(entry.entry_id)
    patcher.stop()


def eid(hass: HomeAssistant, platform: str, key: str, ident: str) -> str:
    found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{ident}_{key}")
    assert found, f"{platform} {key} not registered"
    return found


async def connect(hass, ble_env, entry):
    ble_env.advert()
    await wait_until(lambda: entry.runtime_data.ble_connected)
    await hass.async_block_till_done()
    return FakeBleSession.instances[0]


# -- link rules ------------------------------------------------------------------


async def test_local_mode_never_connects_until_the_base_is_heard(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        assert FakeBleSession.instances == [] and FakeSession.instances == []
        assert entry.runtime_data.ble_link.state is LinkState.IDLE
        await connect(hass, ble_env, entry)
        assert len(FakeBleSession.instances) == 1
    finally:
        await teardown(hass, entry, patcher)


async def test_local_mode_uses_no_account_and_no_cloud(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL, cloud_present=True)
    try:
        session = await connect(hass, ble_env, entry)
        session.on_payload(GRILL_70F + SENSOR_23_0)
        await hass.async_block_till_done()
        assert hass.states.get(eid(hass, "sensor", "grill", BLE_ID)).state == "21.1"
        assert entry.runtime_data.cloud_link is None
        assert FakeSession.instances == []
    finally:
        await teardown(hass, entry, patcher)


async def test_hybrid_uses_both_links(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_HYBRID, cloud_present=True)
    try:
        await wait_until(lambda: entry.runtime_data.cloud_link.state is LinkState.ONLINE)
        await connect(hass, ble_env, entry)
        FakeSession.instances[0].on_payload(GRILL_70F)  # temperatures keep flowing from the cloud
        await hass.async_block_till_done()
        assert hass.states.get(eid(hass, "sensor", "grill", MAC)).state == "21.1"
    finally:
        await teardown(hass, entry, patcher)


async def test_cloud_mode_has_no_fan_entities_and_never_touches_bluetooth(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_CLOUD)
    try:
        registry = er.async_get(hass)
        for platform, key in (("switch", "fan"), ("switch", "bluetooth_connection"), ("select", "fan_mode"), ("number", "fan_duration")):
            assert registry.async_get_entity_id(platform, DOMAIN, f"{MAC}_{key}") is None
        assert ble_env.callbacks == [] and FakeBleSession.instances == []
    finally:
        await teardown(hass, entry, patcher)


async def test_all_four_probe_sensors_exist(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_CLOUD)
    try:
        for key in ("grill", "sensor_1", "sensor_2", "sensor_3", "sensor_4"):
            eid(hass, "sensor", key, MAC)
    finally:
        await teardown(hass, entry, patcher)


# -- the bluetooth switch -----------------------------------------------------------


async def test_bluetooth_switch_releases_the_base_for_the_phone_app(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        session = await connect(hass, ble_env, entry)
        switch = eid(hass, "switch", "bluetooth_connection", BLE_ID)
        assert hass.states.get(switch).state == "on"

        await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
        assert session.closed and not entry.runtime_data.ble_connected
        ble_env.advert()  # the base is still there, but we must stay away
        await hass.async_block_till_done()
        assert len(FakeBleSession.instances) == 1
        assert hass.states.get(switch).state == "off"

        await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
        await wait_until(lambda: entry.runtime_data.ble_connected)
        assert len(FakeBleSession.instances) == 2
    finally:
        await teardown(hass, entry, patcher)


# -- the fan ------------------------------------------------------------------------


async def test_nothing_is_ever_written_without_a_user_action(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        session = await connect(hass, ble_env, entry)
        session.on_payload(GRILL_70F + SENSOR_23_0)
        await hass.async_block_till_done()
        await hass.async_block_till_done()
        assert session.writes == []
        # ... and the fan state is unknown (not "off") until the base says something
        assert hass.states.get(eid(hass, "switch", "fan", BLE_ID)).state == "unknown"
    finally:
        await teardown(hass, entry, patcher)


async def test_fan_switch_starts_and_stops_with_the_chosen_settings(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        session = await connect(hass, ble_env, entry)
        fan = eid(hass, "switch", "fan", BLE_ID)
        hub = entry.runtime_data
        hub.fan_seconds, hub.fan_target_c = 90, 200

        await hass.services.async_call("switch", "turn_on", {"entity_id": fan}, blocking=True)
        assert session.writes == [build_fan_command(FanMode.TIMER, 90, 200, FanStrength.CONTINUOUS)]
        assert hass.states.get(fan).state == "on"

        await hass.services.async_call("switch", "turn_off", {"entity_id": fan}, blocking=True)
        assert session.writes[-1] == build_fan_command(FanMode.STOPPED, 90, 200, FanStrength.CONTINUOUS)
        assert hass.states.get(fan).state == "off"
    finally:
        await teardown(hass, entry, patcher)


async def test_fan_duration_entity_shows_minutes_and_sets_seconds(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        duration = eid(hass, "number", "fan_duration", BLE_ID)
        assert hass.states.get(duration).attributes["unit_of_measurement"] == "min"
        assert hass.states.get(duration).state == "10"  # hub default 600 s
        await hass.services.async_call(
            "number", "set_value", {"entity_id": duration, "value": 5}, blocking=True
        )
        assert entry.runtime_data.fan_seconds == 300
        assert hass.states.get(duration).state == "5"
    finally:
        await teardown(hass, entry, patcher)


async def test_unconfirmed_command_is_reported_not_assumed(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        await connect(hass, ble_env, entry)
        FakeBleSession.confirm = False
        with patch("custom_components.chefstemp_s1.hub.FAN_CONFIRM_TIMEOUT", 0.1), pytest.raises(HomeAssistantError):
            await hass.services.async_call("switch", "turn_on", {"entity_id": eid(hass, "switch", "fan", BLE_ID)}, blocking=True)
        assert hass.states.get(eid(hass, "switch", "fan", BLE_ID)).state == "unknown"
    finally:
        await teardown(hass, entry, patcher)


async def test_fan_cannot_be_started_without_a_bluetooth_connection(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        fan = eid(hass, "switch", "fan", BLE_ID)
        assert hass.states.get(fan).state == "unavailable"
        with pytest.raises(HomeAssistantError):
            await entry.runtime_data.async_fan_start()
        assert FakeBleSession.instances == []
    finally:
        await teardown(hass, entry, patcher)


async def test_changing_settings_while_stopped_sends_nothing_but_applies_while_running(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        session = await connect(hass, ble_env, entry)
        select = eid(hass, "select", "fan_style", BLE_ID)
        await hass.services.async_call("select", "select_option", {"entity_id": select, "option": "breathing"}, blocking=True)
        assert session.writes == []  # not running: only stored

        await hass.services.async_call("switch", "turn_on", {"entity_id": eid(hass, "switch", "fan", BLE_ID)}, blocking=True)
        assert len(session.writes) == 1
        await hass.services.async_call("select", "select_option", {"entity_id": select, "option": "continuous"}, blocking=True)
        assert len(session.writes) == 2  # running: applied immediately
        assert session.writes[-1][:2] == b"\xaa\x55" and session.writes[-1][-2] == FanStrength.CONTINUOUS
    finally:
        await teardown(hass, entry, patcher)


async def test_settings_start_from_what_the_fan_reports(hass, ble_env) -> None:
    from .common import fan_confirmation

    entry, patcher = await setup(hass, MODE_LOCAL)
    try:
        session = await connect(hass, ble_env, entry)
        session.on_payload(fan_confirmation(bytes.fromhex("09000258" "00d1" "01")))  # stopped, 600 s, 209 C, breathing
        await hass.async_block_till_done()
        hub = entry.runtime_data
        assert (hub.fan_seconds, hub.fan_target_c, hub.fan_strength) == (600, 209, FanStrength.BREATHING)
    finally:
        await teardown(hass, entry, patcher)


# -- units ----------------------------------------------------------------------------


async def test_fahrenheit_is_used_for_temperatures_and_the_fan_target(hass, ble_env) -> None:
    entry, patcher = await setup(hass, MODE_LOCAL, unit="f")
    try:
        session = await connect(hass, ble_env, entry)
        session.on_payload(GRILL_70F)
        await hass.async_block_till_done()
        grill = hass.states.get(eid(hass, "sensor", "grill", BLE_ID))
        # 21.1 C from the wire (70 F); the °F display keeps the conversion's decimals.
        assert grill.attributes["unit_of_measurement"] == "°F" and grill.state == "69.98"

        target = eid(hass, "number", "fan_target_temperature", BLE_ID)
        await hass.services.async_call("number", "set_value", {"entity_id": target, "value": 375}, blocking=True)
        assert entry.runtime_data.fan_target_c == 191  # sent to the fan in whole degrees Celsius
        assert hass.states.get(target).attributes["unit_of_measurement"] == "°F"
    finally:
        await teardown(hass, entry, patcher)
