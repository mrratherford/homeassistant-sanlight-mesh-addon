"""Tests for SANlight vendor protocol (0A8B0001) codec."""

from __future__ import annotations

import pytest

from app.sanlight_protocol import (
    OP_GET_STATUS,
    OP_SET_BRIGHTNESS,
    OP_SET_BRIGHTNESS_STATUS,
    OP_STATUS,
    SANLIGHT_COMPANY_ID,
    SANLIGHT_VENDOR_MODEL_ID,
    SanlightStatus,
    decode_status_message,
    encode_get_status,
    encode_set_brightness,
    encode_status_message,
    is_set_brightness_ack,
)


def test_protocol_constants_match_sanlight_vendor_model() -> None:
    assert SANLIGHT_COMPANY_ID == 0x0A8B
    assert SANLIGHT_VENDOR_MODEL_ID == 0x0A8B0001
    assert OP_SET_BRIGHTNESS == 0xC60A8B
    assert OP_SET_BRIGHTNESS_STATUS == 0xC70A8B
    assert OP_GET_STATUS == 0xC80A8B
    assert OP_STATUS == 0xC90A8B
    # 3-octet Bluetooth Mesh vendor opcodes have bits 7..6 == 0b11 in the first byte
    for opcode in (
        OP_SET_BRIGHTNESS,
        OP_SET_BRIGHTNESS_STATUS,
        OP_GET_STATUS,
        OP_STATUS,
    ):
        assert 0xC00000 <= opcode <= 0xFFFFFF
        assert (opcode & 0xFFFF) == SANLIGHT_COMPANY_ID


@pytest.mark.parametrize(
    ("pct", "expected_on", "expected_brightness"),
    [
        (0, False, 0),
        (20, True, 20),
        (70, True, 70),
        (100, True, 100),
    ],
)
def test_protocol_roundtrip_for_standard_levels(
    pct: int, expected_on: bool, expected_brightness: int
) -> None:
    set_opcode, set_payload = encode_set_brightness(pct)
    assert set_opcode == OP_SET_BRIGHTNESS
    assert set_payload == bytes([expected_brightness])

    status_opcode, status_payload = encode_status_message(pct)
    assert status_opcode == OP_STATUS
    decoded = decode_status_message(0x0002, status_opcode, status_payload)
    assert decoded == SanlightStatus(
        unicast_address=0x0002,
        is_on=expected_on,
        brightness=expected_brightness,
    )


@pytest.mark.parametrize(
    ("raw_pct", "expected_brightness"),
    [
        (-10, 0),
        (1, 20),
        (15, 20),
        (120, 100),
    ],
)
def test_encode_set_brightness_normalizes_evo5_curve(
    raw_pct: int, expected_brightness: int
) -> None:
    opcode, payload = encode_set_brightness(raw_pct)
    assert opcode == OP_SET_BRIGHTNESS
    assert payload == bytes([expected_brightness])


def test_encode_get_status_returns_valid_vendor_opcode() -> None:
    opcode, payload = encode_get_status()
    assert opcode == OP_GET_STATUS
    assert isinstance(payload, bytes)


def test_decode_status_message_ignores_unknown_or_malformed_messages() -> None:
    assert decode_status_message(0x0002, OP_SET_BRIGHTNESS, b"\x46") is None
    assert decode_status_message(0x0002, 0xD00001, b"\x46") is None
    assert decode_status_message(0x0002, OP_STATUS, b"") is None
    assert decode_status_message(0x0002, OP_STATUS, b"\x65") is None  # 101 > 100
    assert decode_status_message(0x0000, OP_STATUS, b"\x46") is None


def test_is_set_brightness_ack() -> None:
    assert is_set_brightness_ack(0x0002, OP_SET_BRIGHTNESS_STATUS) is True
    assert is_set_brightness_ack(0x0002, OP_STATUS) is False
    assert is_set_brightness_ack(0x0000, OP_SET_BRIGHTNESS_STATUS) is False
    assert is_set_brightness_ack(True, OP_SET_BRIGHTNESS_STATUS) is False
