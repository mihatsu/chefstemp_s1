"""MQTT session to the vendor's broker (read-only).

Subscribes to one topic, the base's own device topic, and never publishes.
Uses a fresh paho client for every session so no state leaks between attempts,
and turns paho's own automatic reconnect off: reconnect policy belongs to
``link.S1Link`` so it can honour presence and backoff.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Any

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from .const import BROKER_HOST, BROKER_KEEPALIVE, BROKER_PORT
from .link import AuthRefused, ConnectFailed

_LOGGER = logging.getLogger(__name__)

# CONNACK return codes (MQTT 3.1.1 / 5) that mean "your credentials are not accepted".
_AUTH_CODES = {4, 5, 134, 135}


class PahoSession:
    """One connection. Safe to ``close()`` repeatedly."""

    def __init__(
        self,
        *,
        loop: asyncio.AbstractEventLoop,
        username: str,
        password: str,
        topic: str,
        on_payload: Any,
        host: str = BROKER_HOST,
        port: int = BROKER_PORT,
    ) -> None:
        self.dropped = asyncio.Event()
        self._loop = loop
        self._username = username
        self._password = password
        self._topic = topic
        self._on_payload = on_payload
        self._host = host
        self._port = port
        self._ready: asyncio.Future[None] = loop.create_future()
        self._client: mqtt.Client | None = None
        self._closed = False

    # -- called from the paho thread: only hand work to the event loop ------

    def _settle(self, error: Exception | None) -> None:
        if self._ready.done():
            return
        if error is None:
            self._ready.set_result(None)
        else:
            self._ready.set_exception(error)

    def _on_connect(self, client: Any, _userdata: Any, _flags: Any, reason_code: Any, _props: Any = None) -> None:
        if reason_code.is_failure:
            code = getattr(reason_code, "value", reason_code)
            error: Exception = (
                AuthRefused("login refused") if code in _AUTH_CODES else ConnectFailed(f"connect refused ({code})")
            )
            self._loop.call_soon_threadsafe(self._settle, error)
            return
        client.subscribe(self._topic, qos=0)

    def _on_subscribe(self, _client: Any, _userdata: Any, _mid: Any, reason_codes: Any, _props: Any = None) -> None:
        refused = any(getattr(rc, "is_failure", False) for rc in reason_codes)
        self._loop.call_soon_threadsafe(self._settle, AuthRefused("subscription refused") if refused else None)

    def _on_message(self, _client: Any, _userdata: Any, message: Any) -> None:
        if not self._closed and message.topic == self._topic:
            self._loop.call_soon_threadsafe(self._deliver, bytes(message.payload))

    def _on_disconnect(self, _client: Any, _userdata: Any, _flags: Any, _reason_code: Any, _props: Any = None) -> None:
        self._loop.call_soon_threadsafe(self._lost)

    def _on_connect_fail(self, _client: Any, _userdata: Any) -> None:
        self._loop.call_soon_threadsafe(self._settle, ConnectFailed("cannot reach the server"))

    # -- event loop side -----------------------------------------------------

    def _deliver(self, payload: bytes) -> None:
        if not self._closed:
            self._on_payload(payload)

    def _lost(self) -> None:
        self._settle(ConnectFailed("disconnected"))
        self.dropped.set()

    async def connect(self) -> None:
        """Connect and subscribe; return once the subscription is granted."""
        client = mqtt.Client(
            CallbackAPIVersion.VERSION2,
            client_id=f"ha_{secrets.token_hex(8)}",
            protocol=mqtt.MQTTv311,
            reconnect_on_failure=False,
        )
        client.username_pw_set(self._username, self._password)
        client.on_connect = self._on_connect
        client.on_subscribe = self._on_subscribe
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        client.on_connect_fail = self._on_connect_fail
        self._client = client
        client.connect_async(self._host, self._port, keepalive=BROKER_KEEPALIVE)
        client.loop_start()
        await self._ready

    async def close(self) -> None:
        """Disconnect and stop the network thread."""
        self._closed = True
        if self._ready.done() and not self._ready.cancelled():
            self._ready.exception()  # mark retrieved, so asyncio does not warn
        client, self._client = self._client, None
        if client is None:
            return
        try:
            client.disconnect()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("disconnect failed", exc_info=True)
        await self._loop.run_in_executor(None, client.loop_stop)


async def async_validate_login(
    *,
    username: str,
    password: str,
    topic: str,
    host: str = BROKER_HOST,
    port: int = BROKER_PORT,
    timeout: float = 15.0,
) -> None:
    """Try one login. Raises AuthRefused or ConnectFailed. One attempt, no retries."""
    loop = asyncio.get_running_loop()
    session = PahoSession(
        loop=loop,
        username=username,
        password=password,
        topic=topic,
        on_payload=lambda _p: None,
        host=host,
        port=port,
    )
    try:
        await asyncio.wait_for(session.connect(), timeout)
    except TimeoutError as err:
        raise ConnectFailed("timeout") from err
    finally:
        await session.close()
