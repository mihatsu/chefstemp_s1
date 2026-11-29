"""The real paho-based session against a fake broker."""

from __future__ import annotations

import asyncio
import socket

import pytest

from custom_components.chefstemp_s1.link import AuthRefused, ConnectFailed
from custom_components.chefstemp_s1.mqtt_session import PahoSession, async_validate_login

from .fake_broker import FakeBroker

TOPIC = "001122334455"

# This module talks to a fake broker on loopback, which the HA test plugin blocks by default.
pytestmark = pytest.mark.usefixtures("socket_enabled")


@pytest.fixture
async def broker():
    broker = FakeBroker(allowed_topic=TOPIC)
    await broker.start()
    yield broker
    await broker.stop()


def session_for(broker: FakeBroker, received: list[bytes], *, password: str = "correct", topic: str = TOPIC):
    return PahoSession(
        loop=asyncio.get_running_loop(),
        username="iOS_example",
        password=password,
        topic=topic,
        on_payload=received.append,
        host="127.0.0.1",
        port=broker.port,
    )


async def test_subscribes_to_its_own_topic_and_delivers_messages(broker) -> None:
    broker.messages = [b"one", b"two"]
    received: list[bytes] = []
    session = session_for(broker, received)
    await asyncio.wait_for(session.connect(), 5)
    for _ in range(100):
        if len(received) == 2:
            break
        await asyncio.sleep(0.02)
    await session.close()
    assert received == [b"one", b"two"]
    assert broker.subscriptions == [TOPIC]  # exactly one subscription, no wildcard
    assert broker.publishes_from_client == 0  # read-only
    assert broker.connects[0]["client_id"].startswith("ha_")  # never the base's or the app's id


async def test_wrong_password_is_reported_as_refused(broker) -> None:
    session = session_for(broker, [], password="wrong")
    with pytest.raises(AuthRefused):
        await asyncio.wait_for(session.connect(), 5)
    await session.close()
    assert len(broker.connects) == 1  # one attempt only: paho did not retry on its own


async def test_denied_subscription_is_reported_as_refused(broker) -> None:
    session = session_for(broker, [], topic="FFFFFFFFFFFF")
    with pytest.raises(AuthRefused):
        await asyncio.wait_for(session.connect(), 5)
    await session.close()


async def test_server_hanging_up_sets_dropped(broker) -> None:
    broker.messages = [b"x"]
    broker.hang_up_after_messages = True
    session = session_for(broker, [])
    await asyncio.wait_for(session.connect(), 5)
    await asyncio.wait_for(session.dropped.wait(), 5)
    await session.close()


async def test_unreachable_server_fails_fast_without_retry_loop() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    session = PahoSession(
        loop=asyncio.get_running_loop(),
        username="u",
        password="p",
        topic=TOPIC,
        on_payload=lambda _p: None,
        host="127.0.0.1",
        port=closed_port,
    )
    with pytest.raises(ConnectFailed):
        await asyncio.wait_for(session.connect(), 5)
    await asyncio.wait_for(session.close(), 5)


async def test_close_is_idempotent_and_stops_delivery(broker) -> None:
    received: list[bytes] = []
    session = session_for(broker, received)
    await asyncio.wait_for(session.connect(), 5)
    await session.close()
    await session.close()
    session._deliver(b"late")
    assert received == []


async def test_validate_login_makes_one_attempt(broker) -> None:
    await async_validate_login(
        username="iOS_example", password="correct", topic=TOPIC, host="127.0.0.1", port=broker.port
    )
    with pytest.raises(AuthRefused):
        await async_validate_login(
            username="iOS_example", password="nope", topic=TOPIC, host="127.0.0.1", port=broker.port
        )
    assert [c["ok"] for c in broker.connects] == [True, False]  # exactly one attempt each
