"""Frame parser for the ChefsTemp ProTemp S1 base station.

Pure Python, no Home Assistant imports, so it can be tested on its own.

The base publishes small binary frames (relayed by the vendor's broker on a
per-device topic). One MQTT message can hold several frames, and may carry
unrelated bytes before, between or after them. A data frame looks like::

    aa 55 <seq> a4 06 <cmd> <len> <data * len> <checksum>

``checksum`` is ``(sum(seq .. last data byte) - 1) & 0xFF``. Frames of other
shapes (for example the ``aa 55 53 81 ...`` frames) are skipped.

This module only decodes. It never builds frames to send, and it never trusts
a frame whose checksum or length is wrong.
"""

from __future__ import annotations

import enum
from collections.abc import Iterator
from dataclasses import dataclass

HEADER = b"\xaa\x55"
_DATA_TYPE = 0xA4
_DATA_MARKER = 0x06  # temperature and status frames
_FAN_MARKER = 0x07  # fan state frames (the base's confirmation of a fan command)
_COMMAND_TYPE = 0x81  # frames written to the base (phone/Home Assistant -> base)
# The base silently ignores commands whose sequence byte is not this value
# (verified on a real device: 0x60 was ignored, 0x53 accepted).
COMMAND_SEQ = 0x53

CMD_BATTERY = 0x10  # value 60 observed, meaning unconfirmed: not decoded
CMD_SENSOR_1 = 0x20
# Channels 2-4 follow channel 1 (CH2 = 0x21 seen on a real device).
CMD_SENSOR_2 = 0x21
CMD_SENSOR_3 = 0x22
CMD_SENSOR_4 = 0x23
CMD_STATUS = 0x50  # meaning unconfirmed: not decoded
CMD_GRILL_MINMAX = 0x70
CMD_GRILL = 0x71

# Physical plausibility window for any reading, in degrees Celsius. Anything
# outside is treated as "no reading" instead of being shown to the user.
MIN_VALID_C = -60.0
MAX_VALID_C = 500.0


class Kind(enum.Enum):
    """What a measurement describes."""

    GRILL = "grill"
    SENSOR_1 = "sensor_1"
    SENSOR_2 = "sensor_2"
    SENSOR_3 = "sensor_3"
    SENSOR_4 = "sensor_4"
    GRILL_MAX = "grill_max"
    GRILL_MIN = "grill_min"


@dataclass(frozen=True, slots=True)
class Frame:
    """One checksum-verified frame."""

    seq: int
    cmd: int
    data: bytes
    marker: int = _DATA_MARKER


@dataclass(frozen=True, slots=True)
class Measurement:
    """A decoded temperature. ``celsius`` is None when the device reports no reading."""

    kind: Kind
    celsius: float | None


def checksum(body: bytes) -> int:
    """Checksum over ``seq .. last data byte`` of a frame."""
    return (sum(body) - 1) & 0xFF


def iter_frames(payload: bytes) -> Iterator[Frame]:
    """Yield every well-formed data frame found in ``payload``.

    Bytes that do not form a valid frame (wrong marker, truncated, bad
    checksum) are skipped one position at a time, so one corrupt frame cannot
    hide the valid frames after it. Never raises on arbitrary input.
    """
    i = 0
    size = len(payload)
    while True:
        i = payload.find(HEADER, i)
        if i < 0 or i + 7 > size:
            return
        seq = payload[i + 2]
        if payload[i + 3] != _DATA_TYPE or payload[i + 4] not in (_DATA_MARKER, _FAN_MARKER):
            i += 1
            continue
        cmd = payload[i + 5]
        length = payload[i + 6]
        end = i + 7 + length  # index of the checksum byte
        if end >= size or checksum(payload[i + 2 : end]) != payload[end]:
            i += 1
            continue
        yield Frame(seq=seq, cmd=cmd, data=bytes(payload[i + 7 : end]), marker=payload[i + 4])
        i = end + 1


def _celsius(raw: int, scale: float) -> float | None:
    value = raw * scale
    if not MIN_VALID_C <= value <= MAX_VALID_C:
        return None
    return round(value, 1)


def _f_to_c(raw_f: int) -> float | None:
    """Convert a whole-degrees-Fahrenheit reading to Celsius, same plausibility window.

    shortcut: the base sends 0x71/0x70 in the phone app's unit, seen as whole
    degrees Fahrenheit; if a device ever sends Celsius here, this needs a unit
    switch instead of a fixed conversion.
    """
    value = (raw_f - 32) * 5 / 9
    if not MIN_VALID_C <= value <= MAX_VALID_C:
        return None
    return round(value, 1)


def _int16(data: bytes) -> int:
    return int.from_bytes(data, "big", signed=True)


_SENSOR_COMMANDS: dict[int, Kind] = {
    CMD_SENSOR_1: Kind.SENSOR_1,
    CMD_SENSOR_2: Kind.SENSOR_2,
    CMD_SENSOR_3: Kind.SENSOR_3,
    CMD_SENSOR_4: Kind.SENSOR_4,
}


_SENSOR_DATA_LENGTHS = (6, 14)


def decode_frame(frame: Frame) -> list[Measurement]:
    """Decode one frame. Unknown or malformed commands give an empty list."""
    if frame.marker != _DATA_MARKER:
        return []
    data = frame.data
    if frame.cmd == CMD_GRILL and len(data) == 2:
        # Whole degrees Fahrenheit. 0xFF00 is sent right after boot (no reading yet).
        return [Measurement(Kind.GRILL, _f_to_c(_int16(data)))]
    if frame.cmd in _SENSOR_COMMANDS and len(data) in _SENSOR_DATA_LENGTHS:
        # data[0:2] is 0x0032 in every real reading and 0x0000 in the one
        # frame seen with no sensor attached; treat zero as "no reading".
        # data[2:4] is tenths of a degree Celsius. data[4:6] is not understood.
        # A 14-byte variant (newer probe type in CH2 = cmd 0x21; the older type sends 6 bytes) keeps the same
        # first four bytes; the other ten bytes are not understood, so ignored.
        if data[0:2] == b"\x00\x00":
            return [Measurement(_SENSOR_COMMANDS[frame.cmd], None)]
        return [Measurement(_SENSOR_COMMANDS[frame.cmd], _celsius(_int16(data[2:4]), 0.1))]
    if frame.cmd == CMD_GRILL_MINMAX and len(data) == 4:
        return [
            Measurement(Kind.GRILL_MAX, _f_to_c(_int16(data[0:2]))),
            Measurement(Kind.GRILL_MIN, _f_to_c(_int16(data[2:4]))),
        ]
    return []


def is_known_command(cmd: int) -> bool:
    """True for commands this module decodes or deliberately ignores."""
    return cmd in _SENSOR_COMMANDS or cmd == CMD_FAN or cmd in (
        CMD_GRILL,
        CMD_GRILL_MINMAX,
        CMD_BATTERY,
        CMD_STATUS,
    )


def decode_payload(payload: bytes) -> list[Measurement]:
    """Decode every frame in one MQTT message payload."""
    measurements: list[Measurement] = []
    for frame in iter_frames(payload):
        measurements.extend(decode_frame(frame))
    return measurements


# -- the fan (Breezo) ------------------------------------------------------------
#
# The fan is driven through the base. A command and the base's confirmation share
# one layout:  09 <mode> <seconds, be16> <target deg C, be16> <strength>

CMD_FAN = 0x20
_FAN_DATA_LEN = 7
_FAN_DATA_TAG = 0x09

FAN_MIN_SECONDS = 1
FAN_MAX_SECONDS = 5999  # 99:59
FAN_MIN_TARGET_C = 50
FAN_MAX_TARGET_C = 400


class FanMode(enum.IntEnum):
    """What the fan is doing."""

    STOPPED = 0
    TIMER = 1  # blow for a set time
    TEMPERATURE = 2  # blow whenever the grill is below the target


class FanStrength(enum.IntEnum):
    """How the fan blows in timer mode."""

    BREATHING = 1
    CONTINUOUS = 2


@dataclass(frozen=True, slots=True)
class FanState:
    """The fan's settings and mode, as confirmed by the base."""

    mode: FanMode
    seconds: int
    target_c: int
    strength: FanStrength

    @property
    def running(self) -> bool:
        return self.mode is not FanMode.STOPPED


def build_fan_command(
    mode: FanMode, seconds: int, target_c: int, strength: FanStrength, *, seq: int = COMMAND_SEQ
) -> bytes:
    """Build the frame that sets the fan's mode and settings.

    Raises ValueError for values outside the ranges the app uses, so a bad
    number can never reach the device.
    """
    mode, strength = FanMode(mode), FanStrength(strength)
    if not FAN_MIN_SECONDS <= seconds <= FAN_MAX_SECONDS:
        raise ValueError(f"seconds must be {FAN_MIN_SECONDS}..{FAN_MAX_SECONDS}")
    if not FAN_MIN_TARGET_C <= target_c <= FAN_MAX_TARGET_C:
        raise ValueError(f"target must be {FAN_MIN_TARGET_C}..{FAN_MAX_TARGET_C} deg C")
    body = (
        bytes([seq, _COMMAND_TYPE, _FAN_MARKER, CMD_FAN, _FAN_DATA_LEN, _FAN_DATA_TAG, int(mode)])
        + seconds.to_bytes(2, "big")
        + target_c.to_bytes(2, "big")
        + bytes([int(strength)])
    )
    return HEADER + body + bytes([checksum(body)])


def decode_fan_state(frame: Frame) -> FanState | None:
    """Decode the base's fan confirmation frame, or None if this is not one."""
    data = frame.data
    if (
        frame.marker != _FAN_MARKER
        or frame.cmd != CMD_FAN
        or len(data) != _FAN_DATA_LEN
        or data[0] != _FAN_DATA_TAG
    ):
        return None
    try:
        return FanState(
            mode=FanMode(data[1]),
            seconds=int.from_bytes(data[2:4], "big"),
            target_c=int.from_bytes(data[4:6], "big"),
            strength=FanStrength(data[6]),
        )
    except ValueError:
        return None


def decode_fan_states(payload: bytes) -> list[FanState]:
    """Every fan state found in one message."""
    states = []
    for frame in iter_frames(payload):
        state = decode_fan_state(frame)
        if state is not None:
            states.append(state)
    return states
