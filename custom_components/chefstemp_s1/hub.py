"""Holds the latest readings and owns the presence-gated link."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothCallbackMatcher, BluetoothChange, BluetoothScanningMode
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .ble_session import BleSession
from .const import (
    AVAILABILITY_TICK_SECONDS,
    BLE_SEEN_FOR_SECONDS,
    CONF_BLE_ADDRESS,
    CONF_MAC,
    CONF_MODE,
    CONF_UNIT,
    DOMAIN,
    FAN_CONFIRM_TIMEOUT,
    FRESH_FOR_SECONDS,
    MODE_CLOUD,
    MODE_HYBRID,
    MODE_LOCAL,
    UNIT_C,
    broker_username,
    normalize_ble_address,
)
from .link import ConnectFailed, LinkState, S1Link, Session, Timings
from .mqtt_session import PahoSession
from .presence import async_ping
from .protocol import (
    FanMode,
    FanState,
    FanStrength,
    Kind,
    build_fan_command,
    decode_fan_states,
    decode_payload,
    is_known_command,
    iter_frames,
)

# Bluetooth is local and cheap, so it reconnects much sooner than the cloud link.
_BLE_TIMINGS = Timings(
    ping_interval=10.0,
    min_connect_interval=5.0,
    backoff_base=10.0,
    backoff_max=300.0,
    silence_timeout=30.0,
    connect_timeout=30.0,
)

_LOGGER = logging.getLogger(__name__)

# Identical payloads this close together are the broker's duplicate delivery.
_DUPLICATE_WINDOW = 1.0


@dataclass(slots=True)
class _Reading:
    celsius: float | None
    at: float


def signal_name(entry_id: str) -> str:
    """Dispatcher signal fired whenever data or availability may have changed."""
    return f"{DOMAIN}_update_{entry_id}"


class S1Hub:
    """One per config entry. Owns the cloud link and/or the Bluetooth link."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.hass = hass
        self.entry = entry
        data = entry.data
        self.mode: str = data.get(CONF_MODE, MODE_CLOUD)
        self.unit: str = data.get(CONF_UNIT, UNIT_C)
        self.has_cloud = self.mode in (MODE_CLOUD, MODE_HYBRID)
        self.has_ble = self.mode in (MODE_LOCAL, MODE_HYBRID)
        self.ble_address: str | None = data.get(CONF_BLE_ADDRESS)
        # Stable id for entities: the base's Wi-Fi MAC when we know it, else its Bluetooth id.
        self.mac: str = data.get(CONF_MAC) or normalize_ble_address(data[CONF_BLE_ADDRESS])
        self._clock = clock
        self._readings: dict[Kind, _Reading] = {}
        self._last_payload: bytes | None = None
        self._last_payload_at = 0.0
        self._last_frame_at: float | None = None
        self._unsub_tick: Callable[[], None] | None = None
        self._unsub_ble: Callable[[], None] | None = None
        self._ble_seen_at: float | None = None
        self.ble_enabled = True

        # Fan: what the base last confirmed, and the settings the next command will use.
        self.fan_state: FanState | None = None
        self.fan_run_mode = FanMode.TIMER
        self.fan_strength = FanStrength.CONTINUOUS
        self.fan_seconds = 600
        self.fan_target_c = 200
        self._settings_seeded = False
        self._echo: tuple[FanMode, asyncio.Future[None]] | None = None

        self.cloud_link: S1Link | None = None
        self.ble_link: S1Link | None = None
        if self.has_cloud:
            self.cloud_link = S1Link(
                session_factory=self._make_cloud_session,
                ping=self._ping,
                on_payload=self._on_payload,
                on_state=self._on_state,
                on_auth_refused=self._on_auth_refused,
                clock=clock,
            )

    # -- lifecycle -----------------------------------------------------------

    def _spawn(self, coro: Any, name: str) -> Any:
        return self.entry.async_create_background_task(self.hass, coro, name)

    def _new_ble_link(self) -> S1Link:
        return S1Link(
            session_factory=self._make_ble_session,
            ping=self._ble_ping,
            on_payload=self._on_payload,
            on_state=self._on_ble_state,
            timings=_BLE_TIMINGS,
            clock=self._clock,
        )

    def start(self) -> None:
        if self.cloud_link is not None:
            self.cloud_link.start(self._spawn)
        if self.has_ble:
            assert self.ble_address is not None  # noqa: S101
            self._unsub_ble = bluetooth.async_register_callback(
                self.hass,
                self._on_advert,
                BluetoothCallbackMatcher(address=self.ble_address, connectable=True),
                BluetoothScanningMode.ACTIVE,
            )
            if bluetooth.async_address_present(self.hass, self.ble_address, connectable=True):
                self._ble_seen_at = self._clock()
            if self.ble_enabled:
                self._start_ble_link()
        self._unsub_tick = async_track_time_interval(
            self.hass, self._tick, timedelta(seconds=AVAILABILITY_TICK_SECONDS)
        )

    def _start_ble_link(self) -> None:
        self.ble_link = self._new_ble_link()
        self.ble_link.start(self._spawn)

    async def async_set_ble_enabled(self, enabled: bool) -> None:
        """Connect to / release the base over Bluetooth (so the phone app can use it)."""
        if not self.has_ble or enabled == self.ble_enabled:
            return
        self.ble_enabled = enabled
        if enabled:
            self._start_ble_link()
        else:
            link, self.ble_link = self.ble_link, None
            if link is not None:
                await link.stop()
            self.fan_state = None
        self._notify()

    async def stop(self) -> None:
        if self._unsub_tick is not None:
            self._unsub_tick()
            self._unsub_tick = None
        if self._unsub_ble is not None:
            self._unsub_ble()
            self._unsub_ble = None
        if self.cloud_link is not None:
            await self.cloud_link.stop()
        if self.ble_link is not None:
            await self.ble_link.stop()

    # -- link plumbing -------------------------------------------------------

    def _make_cloud_session(self, on_payload: Callable[[bytes], None]) -> Session:
        data = self.entry.data
        return PahoSession(
            loop=self.hass.loop,
            username=broker_username(data[CONF_USERNAME]),
            password=data[CONF_PASSWORD],
            topic=self.mac,
            on_payload=on_payload,
        )

    def _make_ble_session(self, on_payload: Callable[[bytes], None]) -> Session:
        assert self.ble_address is not None  # noqa: S101
        return BleSession(hass=self.hass, address=self.ble_address, on_payload=on_payload)

    async def _ping(self) -> bool:
        return await async_ping(self.entry.data[CONF_HOST])

    async def _ble_ping(self) -> bool:
        return self.ble_present

    @property
    def ble_present(self) -> bool:
        """The base was heard over Bluetooth recently."""
        return self._ble_seen_at is not None and self._clock() - self._ble_seen_at <= BLE_SEEN_FOR_SECONDS

    def notify_present(self) -> None:
        if self.cloud_link is not None:
            self.cloud_link.notify_present()

    @callback
    def _on_advert(self, _info: BluetoothServiceInfoBleak, _change: BluetoothChange) -> None:
        self._ble_seen_at = self._clock()
        if self.ble_link is not None:
            self.ble_link.notify_present()

    @callback
    def _on_state(self, _state: LinkState) -> None:
        self._notify()

    @callback
    def _on_ble_state(self, state: LinkState) -> None:
        if state is not LinkState.ONLINE:
            self.fan_state = None  # unknown until the base confirms something again
        self._notify()

    @callback
    def _on_auth_refused(self) -> None:
        self.entry.async_start_reauth(self.hass)

    @callback
    def _tick(self, _now: Any) -> None:
        self._notify()

    def _notify(self) -> None:
        async_dispatcher_send(self.hass, signal_name(self.entry.entry_id))

    @property
    def ble_connected(self) -> bool:
        return self.ble_link is not None and self.ble_link.state is LinkState.ONLINE

    # -- fan -----------------------------------------------------------------

    async def async_fan_command(self, mode: FanMode) -> None:
        """Send the current fan settings with ``mode``, and wait for the base to confirm.

        Only ever called from an explicit user action (a switch, a service call).
        """
        session = self.ble_link.session if self.ble_link is not None else None
        if session is None:
            raise HomeAssistantError("Home Assistant is not connected to the S1 over Bluetooth")
        try:
            frame = build_fan_command(mode, self.fan_seconds, self.fan_target_c, self.fan_strength)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        future: asyncio.Future[None] = self.hass.loop.create_future()
        self._echo = (mode, future)
        try:
            await session.write(frame)  # type: ignore[attr-defined]
            await asyncio.wait_for(future, FAN_CONFIRM_TIMEOUT)
        except TimeoutError as err:
            raise HomeAssistantError("The S1 did not confirm the fan command") from err
        except ConnectFailed as err:
            raise HomeAssistantError("The Bluetooth connection to the S1 was lost") from err
        finally:
            self._echo = None

    async def async_fan_start(self) -> None:
        await self.async_fan_command(self.fan_run_mode)

    async def async_fan_stop(self) -> None:
        await self.async_fan_command(FanMode.STOPPED)

    async def async_fan_settings_changed(self) -> None:
        """A setting changed: if the fan is running, apply it now (like the app does)."""
        if self.fan_state is not None and self.fan_state.running and self.ble_connected:
            await self.async_fan_command(self.fan_run_mode)

    # -- data ----------------------------------------------------------------

    @callback
    def _on_payload(self, payload: bytes) -> None:
        now = self._clock()
        if payload == self._last_payload and now - self._last_payload_at < _DUPLICATE_WINDOW:
            return
        self._last_payload = payload
        self._last_payload_at = now
        for frame in iter_frames(payload):
            if not is_known_command(frame.cmd):
                # Helps people report new frame types. Contains only bytes, no personal data.
                _LOGGER.debug("Unknown S1 frame: cmd=0x%02x data=%s", frame.cmd, frame.data.hex())
        fan_states = decode_fan_states(payload)
        measurements = decode_payload(payload)
        if not measurements and not fan_states:
            return
        self._last_frame_at = now
        for measurement in measurements:
            self._readings[measurement.kind] = _Reading(measurement.celsius, now)
        for state in fan_states:
            self._on_fan_state(state)
        self._notify()

    def _on_fan_state(self, state: FanState) -> None:
        self.fan_state = state
        if not self._settings_seeded:
            # Start from what the fan is currently set to, not from arbitrary defaults.
            self._settings_seeded = True
            self.fan_seconds, self.fan_target_c, self.fan_strength = state.seconds, state.target_c, state.strength
        if self._echo is not None and self._echo[0] is state.mode and not self._echo[1].done():
            self._echo[1].set_result(None)

    def value(self, kind: Kind) -> float | None:
        reading = self._readings.get(kind)
        return reading.celsius if reading else None

    def is_fresh(self, kind: Kind) -> bool:
        """A reading exists, is a real value, and was refreshed recently."""
        reading = self._readings.get(kind)
        return (
            reading is not None
            and reading.celsius is not None
            and self._clock() - reading.at <= FRESH_FOR_SECONDS
        )

    @property
    def online(self) -> bool:
        """The base is connected and sending."""
        linked = any(
            link is not None and link.state is LinkState.ONLINE for link in (self.cloud_link, self.ble_link)
        )
        return (
            linked
            and self._last_frame_at is not None
            and self._clock() - self._last_frame_at <= FRESH_FOR_SECONDS
        )

    def diagnostics(self) -> dict[str, Any]:
        now = self._clock()
        return {
            "mode": self.mode,
            "cloud_link": self.cloud_link.snapshot() if self.cloud_link else None,
            "ble_link": self.ble_link.snapshot() if self.ble_link else None,
            "ble_enabled": self.ble_enabled,
            "fan_state_known": self.fan_state is not None,
            "readings": {
                kind.value: {
                    "has_value": reading.celsius is not None,
                    "age_seconds": round(now - reading.at, 1),
                }
                for kind, reading in self._readings.items()
            },
        }
