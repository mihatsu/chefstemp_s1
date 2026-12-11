"""Config flow: discovery by DHCP, or manual entry; one login check per submit."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak, async_discovered_service_info
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode, TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import (
    BLE_LOCAL_NAME,
    CONF_BLE_ADDRESS,
    CONF_MAC,
    CONF_MODE,
    CONF_UNIT,
    DOMAIN,
    MODE_CLOUD,
    MODE_HYBRID,
    MODE_LOCAL,
    MODES,
    UNIT_C,
    UNITS,
    broker_username,
    normalize_ble_address,
    normalize_mac,
)
from .link import AuthRefused, ConnectFailed
from .mqtt_session import async_validate_login
from .presence import async_resolve_mac, is_local_address

_LOGGER = logging.getLogger(__name__)

_CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        ),
    }
)


async def _check_login(mac: str, username: str, password: str) -> str | None:
    """One login attempt. Returns an error key, or None on success."""
    try:
        await async_validate_login(username=broker_username(username), password=password, topic=mac)
    except AuthRefused:
        return "invalid_auth"
    except (ConnectFailed, OSError):
        return "cannot_connect"
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Unexpected error while checking the login")
        return "unknown"
    return None


class ChefsTempS1ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add an S1: choose Local (Bluetooth), Cloud (Wi-Fi) or Hybrid, and a unit."""

    VERSION = 3

    def __init__(self) -> None:
        self._allowed_modes: tuple[str, ...] = MODES
        self._mode: str = MODE_CLOUD
        self._unit: str = UNIT_C
        self._host: str | None = None
        self._mac: str | None = None
        self._ble_address: str | None = None
        self._username: str | None = None
        self._password: str | None = None

    # -- entry points ----------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Start by choosing how the S1 is reached."""
        return await self.async_step_mode(user_input)

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """The S1 asked for an address on the network (so it is on Wi-Fi)."""
        mac = normalize_mac(discovery_info.macaddress)
        if mac is None:
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(mac)
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.ip})
        self._host, self._mac = discovery_info.ip, mac
        self.context["title_placeholders"] = {"name": f"ProTemp S1 ({mac[-4:]})"}
        return await self.async_step_mode()

    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        """The S1 is advertising over Bluetooth."""
        if any(e.data.get(CONF_BLE_ADDRESS) == discovery_info.address for e in self._async_current_entries()):
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(normalize_ble_address(discovery_info.address))
        self._abort_if_unique_id_configured()
        self._ble_address = discovery_info.address
        self.context["title_placeholders"] = {"name": f"ProTemp S1 ({normalize_ble_address(discovery_info.address)[-4:]})"}
        return await self.async_step_mode()

    # -- mode and unit -----------------------------------------------------------

    async def async_step_mode(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose Local / Cloud / Hybrid, and the temperature unit."""
        if user_input is not None:
            self._mode, self._unit = user_input[CONF_MODE], user_input[CONF_UNIT]
            if self._mode == MODE_LOCAL:
                return await self.async_step_bluetooth_device()
            if self._host is None:
                return await self.async_step_address()
            return await self.async_step_credentials()
        schema = vol.Schema(
            {
                vol.Required(CONF_MODE, default=self._allowed_modes[0]): SelectSelector(
                    SelectSelectorConfig(
                        options=list(self._allowed_modes),
                        translation_key=CONF_MODE,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                vol.Required(CONF_UNIT, default=UNIT_C): SelectSelector(
                    SelectSelectorConfig(options=list(UNITS), translation_key=CONF_UNIT, mode=SelectSelectorMode.LIST)
                ),
            }
        )
        return self.async_show_form(step_id="mode", data_schema=schema)

    # -- Wi-Fi / cloud side ------------------------------------------------------

    async def async_step_address(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The S1's IP address, and optionally its MAC address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            typed_mac = user_input.get(CONF_MAC, "").strip()
            mac: str | None = None
            if not is_local_address(host):
                errors[CONF_HOST] = "invalid_host"
            elif typed_mac:
                mac = normalize_mac(typed_mac)
                if mac is None:
                    errors[CONF_MAC] = "invalid_mac"
            else:
                mac = await async_resolve_mac(self.hass, host)
                if mac is None:
                    errors["base"] = "mac_not_found"
            if not errors and mac is not None:
                await self.async_set_unique_id(mac)
                self._abort_if_unique_id_configured(updates={CONF_HOST: host})
                self._host, self._mac = host, mac
                return await self.async_step_credentials()

        schema = vol.Schema({vol.Required(CONF_HOST): str, vol.Optional(CONF_MAC): str})
        return self.async_show_form(
            step_id="address",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_credentials(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the ChefsTemp account login and check it once."""
        assert self._host is not None and self._mac is not None  # noqa: S101
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await _check_login(self._mac, user_input[CONF_USERNAME].strip(), user_input[CONF_PASSWORD])
            if error is None:
                self._username, self._password = user_input[CONF_USERNAME].strip(), user_input[CONF_PASSWORD]
                if self._mode == MODE_HYBRID and self._ble_address is None:
                    return await self.async_step_bluetooth_device()
                return self._create()
            errors["base"] = error
        return self.async_show_form(
            step_id="credentials",
            data_schema=self.add_suggested_values_to_schema(
                _CREDENTIALS_SCHEMA, user_input and {CONF_USERNAME: user_input[CONF_USERNAME]}
            ),
            errors=errors,
            description_placeholders={"host": self._host},
        )

    # -- Bluetooth side ----------------------------------------------------------

    async def async_step_bluetooth_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the S1 among the bases Home Assistant can hear over Bluetooth."""
        if self._ble_address is None:
            if user_input is not None:
                self._ble_address = user_input[CONF_BLE_ADDRESS]
            else:
                found = {
                    info.address: f"{BLE_LOCAL_NAME} ({normalize_ble_address(info.address)[-4:]})"
                    for info in async_discovered_service_info(self.hass, connectable=True)
                    if info.name == BLE_LOCAL_NAME
                }
                if not found:
                    return self.async_abort(reason="no_bluetooth_device")
                return self.async_show_form(
                    step_id="bluetooth_device",
                    data_schema=vol.Schema({vol.Required(CONF_BLE_ADDRESS): vol.In(found)}),
                )
        if self._mode == MODE_LOCAL:
            await self.async_set_unique_id(normalize_ble_address(self._ble_address))
            self._abort_if_unique_id_configured()
        return self._create()

    # -- finish --------------------------------------------------------------------

    def _create(self) -> ConfigFlowResult:
        identifier = self._mac or normalize_ble_address(self._ble_address or "")
        data: dict[str, Any] = {CONF_MODE: self._mode, CONF_UNIT: self._unit}
        if self._mode in (MODE_CLOUD, MODE_HYBRID):
            data |= {
                CONF_HOST: self._host,
                CONF_MAC: self._mac,
                CONF_USERNAME: self._username,
                CONF_PASSWORD: self._password,
            }
        if self._mode in (MODE_LOCAL, MODE_HYBRID):
            data[CONF_BLE_ADDRESS] = self._ble_address
        return self.async_create_entry(title=f"ProTemp S1 ({identifier[-4:]})", data=data)

    # -- reauth ----------------------------------------------------------------

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The server refused the stored login."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the login again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await _check_login(entry.data[CONF_MAC], user_input[CONF_USERNAME].strip(), user_input[CONF_PASSWORD])
            if error is None:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_USERNAME: user_input[CONF_USERNAME].strip(),
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(_CREDENTIALS_SCHEMA, {CONF_USERNAME: entry.data[CONF_USERNAME]}),
            errors=errors,
        )
