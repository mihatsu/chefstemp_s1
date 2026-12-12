"""Fixtures and fakes shared by the Home Assistant level tests."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.chefstemp_s1.const import (
    CONF_BLE_ADDRESS,
    CONF_MAC,
    CONF_MODE,
    CONF_UNIT,
    DOMAIN,
    MODE_CLOUD,
    MODE_HYBRID,
    MODE_LOCAL,
    normalize_ble_address,
)
from custom_components.chefstemp_s1.protocol import checksum

# Fake identity: never a real device, never a real account.
MAC = "001122334455"
HOST = "192.168.1.50"
ACCOUNT = "example"
PASSWORD = "not-a-real-password"

BLE_ADDRESS = "AA:BB:CC:DD:EE:FF"
BLE_ID = normalize_ble_address(BLE_ADDRESS)  # what entities are keyed on in Local mode

GRILL_70F = bytes.fromhex("aa5557a40671020046b9")  # 70 F on the wire = 21.1 C
SENSOR_23_0 = bytes.fromhex("aa5557a4062006003200e63ca923")


def make_entry(mode: str = MODE_CLOUD, unit: str = "c") -> MockConfigEntry:
    data: dict[str, Any] = {CONF_MODE: mode, CONF_UNIT: unit}
    if mode in (MODE_CLOUD, MODE_HYBRID):
        data |= {CONF_HOST: HOST, CONF_MAC: MAC, CONF_USERNAME: ACCOUNT, CONF_PASSWORD: PASSWORD}
    if mode in (MODE_LOCAL, MODE_HYBRID):
        data[CONF_BLE_ADDRESS] = BLE_ADDRESS
    return MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=BLE_ID if mode == MODE_LOCAL else MAC,
        title="ProTemp S1 (test)",
        data=data,
    )


def fan_confirmation(data: bytes) -> bytes:
    """The base's reply to a fan command: the command's 7 data bytes in a confirmation frame."""
    body = bytes([0x57, 0xA4, 0x07, 0x20, 0x07]) + data
    return b"\xaa\x55" + body + bytes([checksum(body)])


class FakeBleSession:
    """Stands in for BleSession inside the hub; echoes commands like the real base."""

    instances: list[FakeBleSession] = []
    behaviour = "ok"
    confirm = True

    def __init__(self, *, hass: Any, address: str, on_payload: Callable[[bytes], None]) -> None:
        self.dropped = asyncio.Event()
        self.address, self.on_payload = address, on_payload
        self.writes: list[bytes] = []
        self.closed = False
        FakeBleSession.instances.append(self)

    async def connect(self) -> None:
        from custom_components.chefstemp_s1.link import ConnectFailed

        if FakeBleSession.behaviour == "fail":
            raise ConnectFailed

    async def write(self, frame: bytes) -> None:
        self.writes.append(frame)
        if FakeBleSession.confirm:
            self.on_payload(fan_confirmation(frame[7:14]))

    async def close(self) -> None:
        self.closed = True
        self.dropped.set()

    @classmethod
    def reset(cls) -> None:
        cls.instances, cls.behaviour, cls.confirm = [], "ok", True


class FakeSession:
    """Stands in for PahoSession inside the hub."""

    instances: list[FakeSession] = []
    behaviour = "ok"

    def __init__(self, *, loop: Any, username: str, password: str, topic: str, on_payload: Callable[[bytes], None]) -> None:
        self.dropped = asyncio.Event()
        self.username, self.password, self.topic = username, password, topic
        self.on_payload = on_payload
        self.closed = False
        FakeSession.instances.append(self)

    async def connect(self) -> None:
        from custom_components.chefstemp_s1.link import AuthRefused, ConnectFailed

        if FakeSession.behaviour == "auth":
            raise AuthRefused
        if FakeSession.behaviour == "fail":
            raise ConnectFailed

    async def close(self) -> None:
        self.closed = True

    @classmethod
    def reset(cls) -> None:
        cls.instances = []
        cls.behaviour = "ok"


async def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)
