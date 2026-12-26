"""SANlight Bluetooth Mesh vendor protocol (0A8B0001) codec.

All vendor opcodes and payload byte-level encodings for the SANlight EVO 5
vendor model (Company ID ``0x0A8B``, Model ID ``0x0A8B0001``) are isolated
in this module.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.dimming import normalize_brightness

SANLIGHT_COMPANY_ID = 0x0A8B
SANLIGHT_VENDOR_MODEL_ID = 0x0A8B0001

# Verified 3-octet Bluetooth Mesh vendor opcodes from Nibbels/sanlight-mesh-mqtt-gateway:
# bits 7..6 = 0b11 (0xC0..0xFF) | 6-bit opcode, followed by Company ID 0x0A8B (SANlight GmbH).
# On the wire: [0xC0 | op, 0x8B, 0x0A] (little-endian Company ID).
OP_SET_BRIGHTNESS = 0xC60A8B  # 0x06: SetMaxBrightness (0 = off, 20..100 = %)
OP_SET_BRIGHTNESS_STATUS = 0xC70A8B  # 0x07: SetMaxBrightnessStatus (ACK to Set)
OP_GET_STATUS = 0xC80A8B  # 0x08: GetMaxBrightness
OP_STATUS = 0xC90A8B  # 0x09: GetMaxBrightnessStatus (1 byte: 0..100)

MAX_UNICAST_ADDRESS = 0x7FFF


@dataclass(frozen=True)
class SanlightStatus:
    """Decoded status message from a SANlight vendor model element."""

    unicast_address: int
    is_on: bool
    brightness: int


def encode_set_brightness(brightness: int) -> tuple[int, bytes]:
    """Encode a Set Brightness command normalized to the EVO 5 dimming curve.

    Returns ``(opcode, payload)``.
    """
    normalized = normalize_brightness(brightness)
    return OP_SET_BRIGHTNESS, bytes([normalized])


def encode_get_status() -> tuple[int, bytes]:
    """Encode a Get Status query for a SANlight vendor model element.

    Returns ``(opcode, payload)``.
    """
    return OP_GET_STATUS, b""


def encode_status_message(brightness: int) -> tuple[int, bytes]:
    """Encode a vendor status payload for a given brightness percentage."""
    normalized = normalize_brightness(brightness)
    return OP_STATUS, bytes([normalized])


def is_set_brightness_ack(src_address: int, opcode: int) -> bool:
    """Return ``True`` if the incoming message is a SetMaxBrightness ACK (0x07)."""
    if isinstance(src_address, bool) or not (1 <= src_address <= MAX_UNICAST_ADDRESS):
        return False
    return opcode == OP_SET_BRIGHTNESS_STATUS


def decode_status_message(
    src_address: int, opcode: int, payload: bytes
) -> SanlightStatus | None:
    """Decode an incoming SANlight vendor status message.

    Returns ``None`` for non-status opcodes, invalid source addresses, or
    malformed payloads.
    """
    if isinstance(src_address, bool) or not (1 <= src_address <= MAX_UNICAST_ADDRESS):
        return None
    if opcode != OP_STATUS:
        return None
    if not payload or len(payload) < 1:
        return None

    raw_brightness = payload[0]
    if raw_brightness > 100:
        return None

    normalized = normalize_brightness(raw_brightness)
    return SanlightStatus(
        unicast_address=src_address,
        is_on=normalized > 0,
        brightness=normalized,
    )
