"""Bluetooth session to the base, through Home Assistant's Bluetooth stack.

One connection at a time, held while the base is in range. Reads the base's
notification characteristic (the same frames the cloud carries) and writes
commands to its command characteristic. Nothing is ever written except
frames built by ``protocol.build_fan_command``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import BLE_NOTIFY_UUID, BLE_WRITE_UUID
from .link import ConnectFailed

_LOGGER = logging.getLogger(__name__)


class BleSession:
    """Satisfies link.Session, and adds ``write``."""

    def __init__(self, *, hass: HomeAssistant, address: str, on_payload: Callable[[bytes], None]) -> None:
        self._hass = hass
        self._address = address
        self._on_payload = on_payload
        self._client: BleakClient | None = None
        self.dropped = asyncio.Event()

    async def connect(self) -> None:
        device = bluetooth.async_ble_device_from_address(self._hass, self._address, connectable=True)
        if device is None:
            raise ConnectFailed("base not in Bluetooth range")
        try:
            self._client = await establish_connection(
                BleakClientWithServiceCache,
                device,
                "ProTemp S1 Base",
                disconnected_callback=self._on_disconnect,
                max_attempts=2,
            )
            await self._client.start_notify(BLE_NOTIFY_UUID, self._on_notify)
        except (BleakError, TimeoutError, OSError) as err:
            await self.close()
            raise ConnectFailed(type(err).__name__) from err

    def _on_notify(self, _char: object, data: bytearray) -> None:
        self._on_payload(bytes(data))

    def _on_disconnect(self, _client: BleakClient) -> None:
        self._hass.loop.call_soon_threadsafe(self.dropped.set)

    async def write(self, frame: bytes) -> None:
        """Send one command frame (without response, like the app does)."""
        if self._client is None or not self._client.is_connected:
            raise ConnectFailed("not connected")
        await self._client.write_gatt_char(BLE_WRITE_UUID, frame, response=False)

    async def close(self) -> None:
        client, self._client = self._client, None
        self.dropped.set()
        if client is not None:
            try:
                await client.disconnect()
            except (BleakError, TimeoutError, OSError):
                _LOGGER.debug("Bluetooth disconnect failed", exc_info=True)
