"""EVO 5 dimming curve normalization and turn-on brightness resolution."""

from __future__ import annotations

MIN_ACTIVE_BRIGHTNESS = 20
MAX_BRIGHTNESS = 100
DEFAULT_TURN_ON_BRIGHTNESS = 50


def normalize_brightness(pct: int) -> int:
    """Normalize a brightness percentage to the SANlight EVO 5 dimming curve.

    - <= 0 -> 0 (off)
    - 1..20 -> 20 (minimum non-zero dimming level on EVO 5)
    - 21..100 -> exact percentage
    - > 100 -> 100
    """
    if isinstance(pct, bool):
        raise TypeError("Brightness percentage must be an int, not bool.")
    value = int(pct)
    if value <= 0:
        return 0
    if value <= MIN_ACTIVE_BRIGHTNESS:
        return MIN_ACTIVE_BRIGHTNESS
    if value >= MAX_BRIGHTNESS:
        return MAX_BRIGHTNESS
    return value


def resolve_turn_on_brightness(
    last_brightness: int | None,
    fallback: int = DEFAULT_TURN_ON_BRIGHTNESS,
) -> int:
    """Resolve the target brightness for an ON command without an explicit level.

    Restores ``last_brightness`` clamped to ``20..100`` when positive; otherwise
    falls back to ``fallback`` (default 50%), also normalized to ``20..100``.
    """
    if isinstance(fallback, bool):
        raise TypeError("Fallback brightness must be an int, not bool.")
    if fallback <= 0:
        raise ValueError("Fallback brightness must be greater than 0.")

    if last_brightness is None or last_brightness <= 0:
        return normalize_brightness(fallback)
    return normalize_brightness(last_brightness)
