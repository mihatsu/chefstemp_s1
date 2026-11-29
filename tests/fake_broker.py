"""A tiny in-process MQTT 3.1.1 broker for tests (QoS 0 only)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass
class FakeBroker:
    username: str = "iOS_example"
    password: str = "correct"
    allowed_topic: str = "001122334455"
    messages: list[bytes] = field(default_factory=list)  # sent after a successful subscribe
    hang_up_after_messages: bool = False

    # observations
    connects: list[dict] = field(default_factory=list)
    subscriptions: list[str] = field(default_factory=list)
    publishes_from_client: int = 0
    port: int = 0
    _server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    @staticmethod
    async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
        first = (await reader.readexactly(1))[0]
        length = 0
        shift = 0
        while True:
            byte = (await reader.readexactly(1))[0]
            length |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
        return first, await reader.readexactly(length) if length else b""

    @staticmethod
    def _string(data: bytes, pos: int) -> tuple[bytes, int]:
        size = int.from_bytes(data[pos : pos + 2], "big")
        return data[pos + 2 : pos + 2 + size], pos + 2 + size

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                first, body = await self._read_packet(reader)
                kind = first >> 4
                if kind == 1:  # CONNECT
                    _name, pos = self._string(body, 0)
                    flags = body[pos + 1]
                    pos += 4
                    client_id, pos = self._string(body, pos)
                    user = pwd = b""
                    if flags & 0x80:
                        user, pos = self._string(body, pos)
                    if flags & 0x40:
                        pwd, pos = self._string(body, pos)
                    ok = user.decode() == self.username and pwd.decode() == self.password
                    self.connects.append({"client_id": client_id.decode(), "user": user.decode(), "ok": ok})
                    writer.write(bytes([0x20, 0x02, 0x00, 0 if ok else 4]))
                    await writer.drain()
                    if not ok:
                        break
                elif kind == 8:  # SUBSCRIBE
                    packet_id = body[0:2]
                    topic, _pos = self._string(body, 2)
                    self.subscriptions.append(topic.decode())
                    granted = 0 if topic.decode() == self.allowed_topic else 0x80
                    writer.write(bytes([0x90, 0x03]) + packet_id + bytes([granted]))
                    await writer.drain()
                    if granted == 0:
                        for payload in self.messages:
                            body_out = len(topic).to_bytes(2, "big") + topic + payload
                            writer.write(bytes([0x30, len(body_out)]) + body_out)
                        await writer.drain()
                        if self.hang_up_after_messages:
                            break
                elif kind == 3:  # the client published something: it must never
                    self.publishes_from_client += 1
                elif kind == 12:  # PINGREQ
                    writer.write(bytes([0xD0, 0x00]))
                    await writer.drain()
                elif kind == 14:  # DISCONNECT
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
