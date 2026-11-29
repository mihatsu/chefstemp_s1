"""Shared test setup."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/ in tests."""
    yield


class BleEnv:
    """Stands in for Home Assistant's Bluetooth stack, which needs real hardware/dbus."""

    def __init__(self) -> None:
        self.callbacks: list = []
        self.discovered: list = []

    def advert(self) -> None:
        """The base was just heard over Bluetooth."""
        for callback in list(self.callbacks):
            callback(MagicMock(), None)


@pytest.fixture
def ble_env(hass):
    """Use in Home Assistant level tests: fakes the Bluetooth component and its helpers."""
    env = BleEnv()
    hass.config.components.update({"bluetooth", "bluetooth_adapters"})  # satisfy the dependency

    def register(_hass, callback, _matcher, _mode):
        env.callbacks.append(callback)
        return lambda: env.callbacks.remove(callback) if callback in env.callbacks else None

    with (
        patch("custom_components.chefstemp_s1.hub.bluetooth.async_register_callback", side_effect=register),
        patch("custom_components.chefstemp_s1.hub.bluetooth.async_address_present", return_value=False),
        patch(
            "custom_components.chefstemp_s1.config_flow.async_discovered_service_info",
            side_effect=lambda _hass, connectable=True: env.discovered,
        ),
    ):
        yield env
