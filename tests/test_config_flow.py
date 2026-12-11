"""Config flow: mode and unit, discovery (Wi-Fi and Bluetooth), manual entry, reauth, migration."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_DHCP, SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chefstemp_s1.const import (
    BLE_LOCAL_NAME,
    CONF_BLE_ADDRESS,
    CONF_MAC,
    CONF_MODE,
    CONF_UNIT,
    DOMAIN,
    MODE_CLOUD,
    MODE_HYBRID,
    MODE_LOCAL,
)

from .common import ACCOUNT, BLE_ADDRESS, BLE_ID, HOST, MAC, PASSWORD, make_entry

pytestmark = pytest.mark.usefixtures("ble_env")

LOGIN = "custom_components.chefstemp_s1.config_flow._check_login"
RESOLVE = "custom_components.chefstemp_s1.config_flow.async_resolve_mac"
SETUP = "custom_components.chefstemp_s1.async_setup_entry"

DISCOVERY = DhcpServiceInfo(ip=HOST, hostname="hf-lpt270", macaddress=MAC.lower())
CREDENTIALS = {CONF_USERNAME: ACCOUNT, CONF_PASSWORD: PASSWORD}


def ble_info(address: str = BLE_ADDRESS, name: str = BLE_LOCAL_NAME) -> SimpleNamespace:
    return SimpleNamespace(address=address, name=name)


def bluetooth_discovery(address: str = BLE_ADDRESS) -> BluetoothServiceInfoBleak:
    info = MagicMock(spec=BluetoothServiceInfoBleak)
    info.address, info.name = address, BLE_LOCAL_NAME
    return info


async def choose(hass, flow_id, mode: str, unit: str = "c"):
    return await hass.config_entries.flow.async_configure(flow_id, {CONF_MODE: mode, CONF_UNIT: unit})


# -- the mode choice ------------------------------------------------------------------


async def test_user_flow_offers_all_three_modes_and_both_units(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "mode"
    schema = result["data_schema"].schema
    options = {str(k): v for k, v in schema.items()}
    mode_options = next(v for k, v in options.items() if k == CONF_MODE).config["options"]
    unit_options = next(v for k, v in options.items() if k == CONF_UNIT).config["options"]
    assert set(mode_options) == {MODE_LOCAL, MODE_CLOUD, MODE_HYBRID}
    assert set(unit_options) == {"c", "f"}


# -- Cloud ----------------------------------------------------------------------------


async def test_cloud_mode_from_dhcp_discovery(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DISCOVERY)
    assert result["step_id"] == "mode"
    result = await choose(hass, result["flow_id"], MODE_CLOUD, "f")
    assert result["step_id"] == "credentials"
    with patch(LOGIN, AsyncMock(return_value=None)) as login, patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_MODE: MODE_CLOUD, CONF_UNIT: "f", CONF_HOST: HOST, CONF_MAC: MAC, **CREDENTIALS}
    login.assert_awaited_once_with(MAC, ACCOUNT, PASSWORD)  # exactly one login attempt


async def test_every_discovery_route_offers_all_three_modes(hass: HomeAssistant) -> None:
    for source, data in ((SOURCE_DHCP, DISCOVERY), (SOURCE_BLUETOOTH, bluetooth_discovery())):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": source}, data=data)
        mode_field = next(v for k, v in result["data_schema"].schema.items() if str(k) == CONF_MODE)
        assert set(mode_field.config["options"]) == {MODE_LOCAL, MODE_CLOUD, MODE_HYBRID}


async def test_wrong_password_shows_error_and_allows_retry(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DISCOVERY)
    result = await choose(hass, result["flow_id"], MODE_CLOUD)
    with patch(LOGIN, AsyncMock(return_value="invalid_auth")):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "invalid_auth"}
    with patch(LOGIN, AsyncMock(return_value=None)), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_server_unreachable_is_reported(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DISCOVERY)
    result = await choose(hass, result["flow_id"], MODE_CLOUD)
    with patch(LOGIN, AsyncMock(return_value="cannot_connect")):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_rediscovery_updates_the_address_of_a_configured_s1(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    moved = DhcpServiceInfo(ip="192.168.1.77", hostname="hf-lpt270", macaddress=MAC.lower())
    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=moved)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "192.168.1.77"


async def test_manual_cloud_entry_resolves_the_mac_from_the_ip(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await choose(hass, result["flow_id"], MODE_CLOUD)
    assert result["step_id"] == "address"
    with patch(RESOLVE, AsyncMock(return_value=MAC)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    assert result["step_id"] == "credentials"
    with patch(LOGIN, AsyncMock(return_value=None)), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["data"][CONF_MAC] == MAC


async def test_manual_entry_asks_for_the_mac_when_it_cannot_be_found(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await choose(hass, result["flow_id"], MODE_CLOUD)
    with patch(RESOLVE, AsyncMock(return_value=None)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    assert result["errors"] == {"base": "mac_not_found"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST, CONF_MAC: "00:11:22:33:44:55"})
    assert result["step_id"] == "credentials"


async def test_manual_entry_rejects_public_addresses_and_bad_macs(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await choose(hass, result["flow_id"], MODE_CLOUD)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: "8.8.8.8"})
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST, CONF_MAC: "xyz"})
    assert result["errors"] == {CONF_MAC: "invalid_mac"}


async def test_same_s1_cannot_be_added_twice(hass: HomeAssistant) -> None:
    make_entry().add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await choose(hass, result["flow_id"], MODE_CLOUD)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST, CONF_MAC: MAC})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


# -- Local (Bluetooth) ------------------------------------------------------------------


async def test_local_mode_needs_no_account(hass: HomeAssistant, ble_env) -> None:
    ble_env.discovered = [ble_info(), ble_info("11:22:33:44:55:66", name="Some other device")]
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await choose(hass, result["flow_id"], MODE_LOCAL, "f")
    assert result["step_id"] == "bluetooth_device"
    offered = result["data_schema"].schema[CONF_BLE_ADDRESS].container
    assert list(offered) == [BLE_ADDRESS]  # only the S1, not other Bluetooth devices
    with patch(SETUP, return_value=True), patch(LOGIN, AsyncMock()) as login:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_BLE_ADDRESS: BLE_ADDRESS})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_MODE: MODE_LOCAL, CONF_UNIT: "f", CONF_BLE_ADDRESS: BLE_ADDRESS}
    login.assert_not_called()  # no account, nothing sent to the vendor


async def test_local_mode_without_a_nearby_base_aborts_with_advice(hass: HomeAssistant, ble_env) -> None:
    ble_env.discovered = []
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await choose(hass, result["flow_id"], MODE_LOCAL)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_bluetooth_device"


async def test_local_mode_from_bluetooth_discovery(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=bluetooth_discovery()
    )
    with patch(SETUP, return_value=True):
        result = await choose(hass, result["flow_id"], MODE_LOCAL)
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["data"][CONF_BLE_ADDRESS] == BLE_ADDRESS


async def test_already_configured_base_is_not_rediscovered_over_bluetooth(hass: HomeAssistant) -> None:
    make_entry(MODE_HYBRID).add_to_hass(hass)  # a hybrid entry is keyed on the Wi-Fi MAC...
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=bluetooth_discovery()
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"  # ...but is still recognised


# -- Hybrid -------------------------------------------------------------------------------


async def test_hybrid_asks_for_both_the_login_and_the_bluetooth_device(hass: HomeAssistant, ble_env) -> None:
    ble_env.discovered = [ble_info()]
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DISCOVERY)
    result = await choose(hass, result["flow_id"], MODE_HYBRID)
    assert result["step_id"] == "credentials"
    with patch(LOGIN, AsyncMock(return_value=None)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["step_id"] == "bluetooth_device"
    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_BLE_ADDRESS: BLE_ADDRESS})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_MODE: MODE_HYBRID,
        CONF_UNIT: "c",
        CONF_HOST: HOST,
        CONF_MAC: MAC,
        CONF_BLE_ADDRESS: BLE_ADDRESS,
        **CREDENTIALS,
    }


# -- reauth, logging, migration ---------------------------------------------------------------


async def test_reauth_replaces_the_login(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with patch(LOGIN, AsyncMock(return_value=None)), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: ACCOUNT, CONF_PASSWORD: "new-password"}
        )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"


async def test_the_password_is_never_logged(hass: HomeAssistant, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DISCOVERY)
    result = await choose(hass, result["flow_id"], MODE_CLOUD)
    with patch(LOGIN, AsyncMock(return_value="invalid_auth")):
        await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert PASSWORD not in caplog.text


async def test_version_1_entries_become_cloud_mode_in_celsius(hass: HomeAssistant) -> None:
    old = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=MAC,
        data={CONF_HOST: HOST, CONF_MAC: MAC, CONF_USERNAME: ACCOUNT, CONF_PASSWORD: PASSWORD},
    )
    old.add_to_hass(hass)
    with patch("custom_components.chefstemp_s1.async_setup_entry", return_value=True):
        await hass.config_entries.async_setup(old.entry_id)
    assert old.version == 3
    assert old.data[CONF_MODE] == MODE_CLOUD and old.data[CONF_UNIT] == "c"
    assert old.data[CONF_USERNAME] == ACCOUNT  # nothing else touched


async def test_local_mode_chosen_after_wifi_discovery(hass: HomeAssistant, ble_env) -> None:
    """A user whose S1 was found over Wi-Fi can still choose pure Bluetooth."""
    ble_env.discovered = [ble_info()]
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DISCOVERY)
    result = await choose(hass, result["flow_id"], MODE_LOCAL)
    assert result["step_id"] == "bluetooth_device"
    with patch(SETUP, return_value=True), patch(LOGIN, AsyncMock()) as login:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_BLE_ADDRESS: BLE_ADDRESS})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_MODE: MODE_LOCAL, CONF_UNIT: "c", CONF_BLE_ADDRESS: BLE_ADDRESS}
    login.assert_not_called()


async def test_cloud_mode_chosen_after_bluetooth_discovery(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=bluetooth_discovery()
    )
    result = await choose(hass, result["flow_id"], MODE_CLOUD)
    assert result["step_id"] == "address"  # it still needs the S1's Wi-Fi address and the login
