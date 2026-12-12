"""Tests for the frame parser. Frames are real captures (temperatures only)."""

from __future__ import annotations

import pytest

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.chefstemp_s1.protocol import (  # noqa: E402
    Frame,
    Kind,
    Measurement,
    checksum,
    decode_payload,
    iter_frames,
)

# Real frames captured from a base station. 0x71/0x70 carry whole degrees
# Fahrenheit (the base follows the phone app's unit); 0x20 probes stay 0.1 deg C.
GRILL_70F = bytes.fromhex("aa5557a40671020046b9")  # 70 deg F = 21.1 deg C
GRILL_MINMAX = bytes.fromhex("aa5557a4067004002a0014b2")  # max 42 F = 5.6 C, min 20 F = -6.7 C
SENSOR_23_0 = bytes.fromhex("aa5557a4062006003200e63ca923")
SENSOR_36_3 = bytes.fromhex("aa5557a40620060032016b3ca3a3")
SENSOR_40_0 = bytes.fromhex("aa5557a4062006003201903caacf")
SENSOR_NONE = bytes.fromhex("aa5557a406200600000000649d27")
STATUS_FRAME = bytes.fromhex("aa5557a4065002000052")
BATTERYISH = bytes.fromhex("aa5558a40610013c4e")
OTHER_SHAPE = bytes.fromhex("aa55538104050100dd")  # not an a4 06 data frame


def build_frame(seq: int, cmd: int, data: bytes) -> bytes:
    body = bytes([seq, 0xA4, 0x06, cmd, len(data)]) + data
    return b"\xaa\x55" + body + bytes([checksum(body)])


def test_checksum_matches_real_frames() -> None:
    for frame in (GRILL_70F, GRILL_MINMAX, SENSOR_23_0, SENSOR_36_3, STATUS_FRAME, BATTERYISH):
        assert checksum(frame[2:-1]) == frame[-1]


def test_grill_temperature_is_fahrenheit_on_the_wire() -> None:
    assert decode_payload(GRILL_70F) == [Measurement(Kind.GRILL, 21.1)]


def test_grill_min_max_are_fahrenheit_on_the_wire() -> None:
    assert decode_payload(GRILL_MINMAX) == [
        Measurement(Kind.GRILL_MAX, 5.6),
        Measurement(Kind.GRILL_MIN, -6.7),
    ]


def test_sensor_tenths() -> None:
    assert decode_payload(SENSOR_23_0) == [Measurement(Kind.SENSOR_1, 23.0)]
    assert decode_payload(SENSOR_36_3) == [Measurement(Kind.SENSOR_1, 36.3)]
    assert decode_payload(SENSOR_40_0) == [Measurement(Kind.SENSOR_1, 40.0)]


def test_sensor_all_zero_frame_is_no_reading() -> None:
    assert decode_payload(SENSOR_NONE) == [Measurement(Kind.SENSOR_1, None)]


def test_grill_boot_placeholder_is_no_reading() -> None:
    payload = build_frame(0x57, 0x71, bytes.fromhex("ff00"))
    assert decode_payload(payload) == [Measurement(Kind.GRILL, None)]


def test_negative_temperature() -> None:
    payload = build_frame(0x57, 0x71, (-40).to_bytes(2, "big", signed=True))  # -40 deg F = -40 deg C
    assert decode_payload(payload) == [Measurement(Kind.GRILL, -40.0)]


def test_out_of_range_is_no_reading() -> None:
    payload = build_frame(0x57, 0x71, (1000).to_bytes(2, "big", signed=True))  # 1000 F = 538 C
    assert decode_payload(payload) == [Measurement(Kind.GRILL, None)]


def test_several_frames_in_one_message() -> None:
    payload = STATUS_FRAME + SENSOR_23_0
    assert decode_payload(payload) == [Measurement(Kind.SENSOR_1, 23.0)]
    assert [f.cmd for f in iter_frames(payload)] == [0x50, 0x20]


def test_leading_ascii_prefix_is_ignored() -> None:
    payload = b"AAAAAAAAAAAA" + GRILL_70F  # shared-topic style prefix
    assert decode_payload(payload) == [Measurement(Kind.GRILL, 21.1)]


def test_other_frame_shapes_are_skipped() -> None:
    assert decode_payload(OTHER_SHAPE) == []
    assert decode_payload(OTHER_SHAPE + GRILL_70F) == [Measurement(Kind.GRILL, 21.1)]


def test_unknown_commands_are_ignored() -> None:
    assert decode_payload(BATTERYISH) == []
    assert decode_payload(STATUS_FRAME) == []


def test_bad_checksum_is_rejected() -> None:
    corrupted = bytearray(GRILL_70F)
    corrupted[-1] ^= 0x01
    assert decode_payload(bytes(corrupted)) == []


def test_corrupt_frame_does_not_hide_the_next_one() -> None:
    corrupted = bytearray(GRILL_70F)
    corrupted[7] ^= 0xFF
    assert decode_payload(bytes(corrupted) + SENSOR_23_0) == [Measurement(Kind.SENSOR_1, 23.0)]


def test_truncated_frames_are_rejected() -> None:
    for cut in range(1, len(GRILL_70F)):
        assert decode_payload(GRILL_70F[:cut]) == []


def test_wrong_data_length_for_command_is_ignored() -> None:
    payload = build_frame(0x57, 0x71, b"\x00\x15\x00")
    assert decode_payload(payload) == []


def test_frame_fields() -> None:
    assert list(iter_frames(GRILL_70F)) == [Frame(seq=0x57, cmd=0x71, data=b"\x00\x46")]


def test_random_input_never_raises() -> None:
    rng = random.Random(1234)
    for _ in range(2000):
        blob = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 64)))
        decode_payload(blob)
        decode_payload(b"\xaa\x55" + blob)
        decode_payload(b"\xaa\x55\x57\xa4\x06" + blob)


def test_sensors_2_to_4_decode_like_sensor_1() -> None:
    for cmd, kind in ((0x21, Kind.SENSOR_2), (0x22, Kind.SENSOR_3), (0x23, Kind.SENSOR_4)):
        frame = build_frame(0x57, cmd, bytes.fromhex("0032" "00e6" "3ca9"))
        assert decode_payload(frame) == [Measurement(kind, 23.0)]
        assert decode_payload(build_frame(0x57, cmd, bytes(6))) == [Measurement(kind, None)]


def test_sensor_14_byte_frame_decodes_first_reading() -> None:
    # Real frames seen on cmd 0x21 (len 14); only data[2:4] is understood.
    for hexdata, expected in (
        ("0000000064d10000000000000000", None),
        ("0019012f64d10119011801180118", 30.3),
        ("0018014a64da0140014001400140", 33.0),
    ):
        frame = build_frame(0x57, 0x21, bytes.fromhex(hexdata))
        assert decode_payload(frame) == [Measurement(Kind.SENSOR_2, expected)]


def test_unknown_command_is_ignored() -> None:
    assert decode_payload(build_frame(0x57, 0x2F, bytes.fromhex("0032" "00e6" "3ca9"))) == []


# -- fan ------------------------------------------------------------------------

from custom_components.chefstemp_s1.protocol import (  # noqa: E402
    FanMode,
    FanState,
    FanStrength,
    build_fan_command,
    decode_fan_states,
)

# Frames captured from the real phone app talking to a real base.
APP_STOP_DEFAULTS = bytes.fromhex("aa555381072007090002f501030207")
APP_TEMPERATURE_193C_BREATHING = bytes.fromhex("aa555381072007090204eb00c101bd")
APP_TIMER_1001S = bytes.fromhex("aa555381072007090103e90110020a")
BASE_CONFIRMS_TIMER_180S = bytes.fromhex("aa5557a4072007090100b4010302ec")


def test_fan_command_builder_reproduces_real_app_frames() -> None:
    assert build_fan_command(FanMode.STOPPED, 757, 0x0103, FanStrength.CONTINUOUS) == APP_STOP_DEFAULTS
    assert build_fan_command(FanMode.TEMPERATURE, 1259, 193, FanStrength.BREATHING) == APP_TEMPERATURE_193C_BREATHING
    assert build_fan_command(FanMode.TIMER, 1001, 0x0110, FanStrength.CONTINUOUS) == APP_TIMER_1001S


def test_fan_command_uses_the_sequence_byte_the_base_accepts() -> None:
    assert build_fan_command(FanMode.TIMER, 60, 200, FanStrength.CONTINUOUS)[2] == 0x53


@pytest.mark.parametrize(
    ("seconds", "target"),
    [(0, 200), (6000, 200), (-1, 200), (60, 49), (60, 401), (60, 0)],
)
def test_fan_command_rejects_out_of_range_values(seconds: int, target: int) -> None:
    with pytest.raises(ValueError):
        build_fan_command(FanMode.TIMER, seconds, target, FanStrength.CONTINUOUS)


def test_fan_state_is_decoded_from_the_bases_confirmation() -> None:
    assert decode_fan_states(BASE_CONFIRMS_TIMER_180S) == [FanState(FanMode.TIMER, 180, 259, FanStrength.CONTINUOUS)]
    assert decode_fan_states(BASE_CONFIRMS_TIMER_180S)[0].running


def test_fan_frames_never_produce_temperatures() -> None:
    assert decode_payload(BASE_CONFIRMS_TIMER_180S) == []


def test_unknown_fan_mode_or_strength_is_ignored() -> None:
    bad = bytearray(build_fan_command(FanMode.TIMER, 60, 200, FanStrength.CONTINUOUS))
    bad[3] = 0xA4  # turn the command frame into a confirmation-shaped frame
    bad[4] = 0x07
    bad[-1] = checksum(bytes(bad[2:-1]))
    assert decode_fan_states(bytes(bad)) == [FanState(FanMode.TIMER, 60, 200, FanStrength.CONTINUOUS)]
    bad[8] = 9  # mode 9 does not exist
    bad[-1] = checksum(bytes(bad[2:-1]))
    assert decode_fan_states(bytes(bad)) == []
