"""Presence-gated connection manager.

The S1 base is only powered while grilling, and the vendor's server may ban
clients that poll it. So this never contacts the server unless the base is
present on the local network, holds exactly one session at a time, and backs
off hard after trouble.

The class has no Home Assistant or MQTT imports: the session, the local
presence check and the clock are injected, so every rule below is unit tested.

Rules
-----
* No presence (local ping fails and no recent DHCP sighting): no connection.
* At most one session at a time, and at least ``min_connect_interval`` seconds
  between connection attempts.
* After a failed attempt, or a session that never received a frame, wait
  exponentially longer (``backoff_base`` doubling up to ``backoff_max``, with
  jitter).
* A refused login (bad credentials, subscription denied) stops the link for
  good and reports it once, so the user can fix it. It is never retried.
* A session ends when the base goes silent and stops answering locally.
"""

from __future__ import annotations

import asyncio
import enum
import logging
import random
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Protocol

_LOGGER = logging.getLogger(__name__)


class AuthRefused(Exception):
    """The server refused the login or the subscription. Retrying cannot help."""


class ConnectFailed(Exception):
    """The session could not be established (network, timeout, server down)."""


class Session(Protocol):
    """One connection to the vendor's server."""

    dropped: asyncio.Event

    async def connect(self) -> None:
        """Connect and subscribe. Raise AuthRefused or ConnectFailed."""

    async def close(self) -> None:
        """Disconnect. Must be safe to call more than once."""


class LinkState(enum.Enum):
    """Where the link currently is."""

    IDLE = "idle"  # base not present: no connection, no server traffic
    BACKOFF = "backoff"  # base present, waiting before the next attempt
    CONNECTING = "connecting"
    ONLINE = "online"
    AUTH_FAILED = "auth_failed"  # login refused: stopped until reconfigured
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class Timings:
    """All durations are in seconds."""

    ping_interval: float = 30.0
    min_connect_interval: float = 60.0
    backoff_base: float = 60.0
    backoff_max: float = 1800.0
    silence_timeout: float = 60.0
    connect_timeout: float = 20.0
    jitter: float = 0.2


SessionFactory = Callable[[Callable[[bytes], None]], Session]
Spawn = Callable[[Coroutine[Any, Any, None], str], "asyncio.Task[None]"]


class S1Link:
    """Connects to the server only while the base is present."""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        ping: Callable[[], Awaitable[bool]],
        on_payload: Callable[[bytes], None],
        on_state: Callable[[LinkState], None] | None = None,
        on_auth_refused: Callable[[], None] | None = None,
        timings: Timings | None = None,
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._factory = session_factory
        self._ping = ping
        self._on_payload = on_payload
        self._on_state = on_state
        self._on_auth_refused = on_auth_refused
        self.timings = timings or Timings()
        self._clock = clock
        self._rng = rng

        self.state = LinkState.IDLE
        self.failures = 0
        self.connect_attempts = 0
        self.last_frame_at: float | None = None

        self._next_attempt_at = 0.0
        self._seen = False
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._session: Session | None = None
        self._got_frames = False

    # -- public API ---------------------------------------------------------

    def start(self, spawn: Spawn | None = None) -> None:
        """Start the background loop (once)."""
        if self._task is not None:
            return
        coro = self._run()
        if spawn is None:
            self._task = asyncio.get_running_loop().create_task(coro, name="chefstemp_s1 link")
        else:
            self._task = spawn(coro, "chefstemp_s1 link")

    async def stop(self) -> None:
        """Stop the loop and close any open session."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._set_state(LinkState.STOPPED)

    def notify_present(self) -> None:
        """Tell the link the base was just seen (for example a DHCP request)."""
        self._seen = True
        self._wake.set()

    @property
    def session(self) -> Session | None:
        """The open session while the link is online, else None."""
        return self._session if self.state is LinkState.ONLINE else None

    def snapshot(self) -> dict[str, Any]:
        """Non-sensitive status for diagnostics."""
        return {
            "state": self.state.value,
            "failures": self.failures,
            "connect_attempts": self.connect_attempts,
            "seconds_since_last_frame": (
                None if self.last_frame_at is None else round(self._clock() - self.last_frame_at, 1)
            ),
        }

    # -- internals ----------------------------------------------------------

    def _set_state(self, state: LinkState) -> None:
        if state is self.state:
            return
        self.state = state
        if self._on_state is not None:
            try:
                self._on_state(state)
            except Exception:  # noqa: BLE001 - a listener must not break the link
                _LOGGER.exception("State listener failed")

    async def _safe_ping(self) -> bool:
        try:
            return bool(await self._ping())
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Presence check failed", exc_info=True)
            return False

    async def _wait_for_presence(self) -> None:
        """Return once the base is present. Sends nothing to the server."""
        while True:
            if self._seen:
                self._seen = False
                return
            if await self._safe_ping():
                return
            self._set_state(LinkState.IDLE)
            try:
                await asyncio.wait_for(self._wake.wait(), self.timings.ping_interval)
            except TimeoutError:
                pass
            self._wake.clear()

    def _backoff_delay(self) -> float:
        t = self.timings
        base = min(t.backoff_max, t.backoff_base * 2 ** max(0, self.failures - 1))
        return base * (1 + t.jitter * (2 * self._rng() - 1))

    def _register_failure(self) -> None:
        self.failures += 1
        self._next_attempt_at = max(self._next_attempt_at, self._clock() + self._backoff_delay())

    def _handle_payload(self, payload: bytes) -> None:
        self.last_frame_at = self._clock()
        self._got_frames = True
        try:
            self._on_payload(payload)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Payload listener failed")

    async def _close(self, session: Session) -> None:
        try:
            await asyncio.shield(session.close())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Closing the session failed", exc_info=True)
        if self._session is session:
            self._session = None

    async def _serve(self, session: Session) -> None:
        """Hold the session until it drops or the base is gone."""
        t = self.timings
        check = max(0.01, min(10.0, t.silence_timeout / 3))
        while True:
            try:
                await asyncio.wait_for(session.dropped.wait(), check)
            except TimeoutError:
                pass
            if session.dropped.is_set():
                return
            silent_for = self._clock() - (self.last_frame_at or 0.0)
            if silent_for > t.silence_timeout:
                if not await self._safe_ping():
                    return  # the base is gone
                if silent_for > t.silence_timeout * 5:
                    return  # present but never speaks: let backoff decide

    async def _run(self) -> None:
        try:
            while True:
                await self._wait_for_presence()

                delay = self._next_attempt_at - self._clock()
                if delay > 0:
                    self._set_state(LinkState.BACKOFF)
                    await asyncio.sleep(delay)
                    # The base may have been switched off while we waited.
                    if not await self._safe_ping():
                        continue

                self._next_attempt_at = self._clock() + self.timings.min_connect_interval
                self._set_state(LinkState.CONNECTING)
                self.connect_attempts += 1
                session = self._factory(self._handle_payload)
                self._session = session
                try:
                    await asyncio.wait_for(session.connect(), self.timings.connect_timeout)
                except AuthRefused:
                    await self._close(session)
                    self._set_state(LinkState.AUTH_FAILED)
                    if self._on_auth_refused is not None:
                        self._on_auth_refused()
                    return
                except (ConnectFailed, TimeoutError, OSError) as err:
                    _LOGGER.debug("Connection attempt failed: %s", type(err).__name__)
                    await self._close(session)
                    self._register_failure()
                    continue

                self.last_frame_at = self._clock()
                self._got_frames = False
                self._set_state(LinkState.ONLINE)
                try:
                    await self._serve(session)
                finally:
                    await self._close(session)
                if self._got_frames:
                    self.failures = 0
                else:
                    self._register_failure()
                self._set_state(LinkState.IDLE)
        except asyncio.CancelledError:
            if self._session is not None:
                await self._close(self._session)
            raise
