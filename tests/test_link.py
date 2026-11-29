"""Rules of the presence-gated link: when it may and may not touch the server."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import pytest

from custom_components.chefstemp_s1.link import (
    AuthRefused,
    ConnectFailed,
    LinkState,
    S1Link,
    Timings,
)

FAST = Timings(
    ping_interval=0.02,
    min_connect_interval=0.05,
    backoff_base=0.05,
    backoff_max=0.2,
    silence_timeout=0.1,
    connect_timeout=0.2,
    jitter=0.0,
)


class World:
    """Everything the link talks to, observable from the test."""

    def __init__(self) -> None:
        self.present = False
        self.ping_calls = 0
        self.script: list[str] = []  # one entry per connect attempt, default "ok"
        self.attempt_times: list[float] = []
        self.sessions: list[FakeSession] = []
        self.open_now = 0
        self.max_open = 0
        self.states: list[LinkState] = []
        self.payloads: list[bytes] = []
        self.auth_refused_calls = 0

    async def ping(self) -> bool:
        self.ping_calls += 1
        return self.present

    def factory(self, on_payload: Callable[[bytes], None]) -> FakeSession:
        session = FakeSession(self, on_payload)
        self.sessions.append(session)
        return session


class FakeSession:
    def __init__(self, world: World, on_payload: Callable[[bytes], None]) -> None:
        self.dropped = asyncio.Event()
        self.world = world
        self.on_payload = on_payload
        self.is_open = False
        self.closes = 0

    async def connect(self) -> None:
        self.world.attempt_times.append(time.monotonic())
        behaviour = self.world.script.pop(0) if self.world.script else "ok"
        if behaviour == "auth":
            raise AuthRefused
        if behaviour == "fail":
            raise ConnectFailed
        if behaviour == "hang":
            await asyncio.sleep(60)
        self.is_open = True
        self.world.open_now += 1
        self.world.max_open = max(self.world.max_open, self.world.open_now)

    async def close(self) -> None:
        if self.is_open:
            self.is_open = False
            self.world.open_now -= 1
        self.closes += 1


def make_link(world: World) -> S1Link:
    return S1Link(
        session_factory=world.factory,
        ping=world.ping,
        on_payload=world.payloads.append,
        on_state=world.states.append,
        on_auth_refused=lambda: setattr(world, "auth_refused_calls", world.auth_refused_calls + 1),
        timings=FAST,
        rng=lambda: 0.5,
    )


async def until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


@pytest.fixture
async def world():
    return World()


@pytest.fixture
async def link(world):
    link = make_link(world)
    link.start()
    yield link
    await link.stop()


async def test_absent_base_never_touches_the_server(world, link) -> None:
    await asyncio.sleep(0.4)
    assert world.sessions == []
    assert world.ping_calls >= 5  # it keeps checking locally
    assert link.state is LinkState.IDLE


async def test_connects_when_base_appears_and_forwards_frames(world, link) -> None:
    world.present = True
    await until(lambda: link.state is LinkState.ONLINE)
    world.sessions[0].on_payload(b"frame")
    assert world.payloads == [b"frame"]
    assert len(world.sessions) == 1


async def test_disconnects_and_stays_quiet_when_base_goes_away(world, link) -> None:
    world.present = True
    await until(lambda: link.state is LinkState.ONLINE)
    world.sessions[0].on_payload(b"frame")
    world.present = False
    await until(lambda: link.state is LinkState.IDLE)
    assert world.sessions[0].closes >= 1
    await asyncio.sleep(0.5)
    assert len(world.sessions) == 1  # nothing reconnects while the base is away


async def test_base_that_keeps_sending_is_never_dropped(world, link) -> None:
    world.present = False  # ping says no, but frames keep arriving
    link.notify_present()
    await until(lambda: link.state is LinkState.ONLINE)
    for _ in range(12):
        world.sessions[0].on_payload(b"frame")
        await asyncio.sleep(0.03)
    assert link.state is LinkState.ONLINE
    assert len(world.sessions) == 1


async def test_dhcp_sighting_connects_even_if_ping_is_unavailable(world, link) -> None:
    world.present = False
    await asyncio.sleep(0.1)
    assert world.sessions == []
    link.notify_present()
    await until(lambda: link.state is LinkState.ONLINE)
    await until(lambda: link.state is LinkState.IDLE)  # silent and not answering: leaves again
    await asyncio.sleep(0.3)
    assert len(world.sessions) == 1


async def test_refused_login_stops_for_good_and_reports_once(world, link) -> None:
    world.present = True
    world.script = ["auth"]
    await until(lambda: link.state is LinkState.AUTH_FAILED)
    assert world.auth_refused_calls == 1
    await asyncio.sleep(0.5)
    assert len(world.attempt_times) == 1
    assert world.auth_refused_calls == 1


async def test_failures_back_off_exponentially(world, link) -> None:
    world.present = True
    world.script = ["fail", "fail", "fail", "fail"]
    await until(lambda: len(world.attempt_times) >= 5, timeout=3.0)
    gaps = [b - a for a, b in zip(world.attempt_times, world.attempt_times[1:])]
    # backoff_base 0.05, doubling, capped at 0.2
    for gap, minimum in zip(gaps, [0.05, 0.10, 0.20, 0.20]):
        assert gap >= minimum - 0.015


async def test_never_two_sessions_at_once(world, link) -> None:
    world.present = True
    world.script = ["fail", "ok", "ok", "ok"]
    for _ in range(3):
        await until(lambda: link.state is LinkState.ONLINE, timeout=3.0)
        world.sessions[-1].on_payload(b"x")
        world.sessions[-1].dropped.set()
        await until(lambda: link.state is not LinkState.ONLINE)
    assert world.max_open == 1


async def test_minimum_interval_between_attempts_after_clean_drops(world, link) -> None:
    world.present = True
    for _ in range(3):
        await until(lambda n=len(world.sessions): link.state is LinkState.ONLINE and len(world.sessions) > n - 1)
        world.sessions[-1].on_payload(b"x")
        world.sessions[-1].dropped.set()
        await until(lambda: link.state is not LinkState.ONLINE)
        await asyncio.sleep(0.01)
    await until(lambda: len(world.attempt_times) >= 3, timeout=3.0)
    gaps = [b - a for a, b in zip(world.attempt_times, world.attempt_times[1:])]
    assert all(gap >= FAST.min_connect_interval - 0.015 for gap in gaps)


async def test_session_that_never_receives_a_frame_counts_as_a_failure(world, link) -> None:
    world.present = True
    await until(lambda: link.state is LinkState.ONLINE)
    world.sessions[0].dropped.set()  # dropped without a single frame
    await until(lambda: link.failures >= 1)
    first = world.attempt_times[0]
    await until(lambda: len(world.attempt_times) >= 2, timeout=3.0)
    assert world.attempt_times[1] - first >= FAST.backoff_base - 0.015


async def test_a_good_session_resets_the_failure_count(world, link) -> None:
    world.present = True
    world.script = ["fail", "ok"]
    await until(lambda: link.state is LinkState.ONLINE, timeout=3.0)
    assert link.failures == 1
    world.sessions[-1].on_payload(b"x")
    world.sessions[-1].dropped.set()
    await until(lambda: link.failures == 0)


async def test_a_hanging_connect_is_abandoned_and_closed(world, link) -> None:
    world.present = True
    world.script = ["hang"]
    await until(lambda: link.failures >= 1, timeout=3.0)
    assert world.sessions[0].closes >= 1
    assert link.state is not LinkState.ONLINE or len(world.sessions) > 1


async def test_base_switched_off_during_backoff_is_not_contacted(world, link) -> None:
    world.present = True
    world.script = ["fail"]
    await until(lambda: link.state is LinkState.BACKOFF)
    world.present = False
    await asyncio.sleep(0.5)
    assert len(world.attempt_times) == 1


async def test_stop_closes_the_open_session(world) -> None:
    link = make_link(world)
    link.start()
    world.present = True
    await until(lambda: link.state is LinkState.ONLINE)
    await link.stop()
    assert world.sessions[0].closes >= 1
    assert world.open_now == 0
    assert link.state is LinkState.STOPPED
