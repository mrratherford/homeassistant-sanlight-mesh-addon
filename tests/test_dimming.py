"""Tests for SANlight EVO 5 dimming rules."""

from __future__ import annotations

import pytest

from app.dimming import normalize_brightness, resolve_turn_on_brightness


@pytest.mark.parametrize(
    ("raw_pct", "expected"),
    [
        (-10, 0),
        (0, 0),
        (1, 20),
        (19, 20),
        (20, 20),
        (21, 21),
        (70, 70),
        (100, 100),
        (101, 100),
        (255, 100),
    ],
)
def test_normalize_brightness_enforces_evo5_curve(raw_pct: int, expected: int) -> None:
    assert normalize_brightness(raw_pct) == expected


@pytest.mark.parametrize(
    ("last_brightness", "expected"),
    [
        (None, 50),
        (0, 50),
        (-5, 50),
        (15, 20),
        (20, 20),
        (70, 70),
        (120, 100),
    ],
)
def test_resolve_turn_on_brightness_restores_or_falls_back(
    last_brightness: int | None, expected: int
) -> None:
    assert resolve_turn_on_brightness(last_brightness) == expected


def test_resolve_turn_on_brightness_normalizes_custom_fallback() -> None:
    assert resolve_turn_on_brightness(None, fallback=35) == 35
    assert resolve_turn_on_brightness(None, fallback=10) == 20
    assert resolve_turn_on_brightness(0, fallback=150) == 100


def test_resolve_turn_on_brightness_rejects_non_positive_fallback() -> None:
    with pytest.raises(ValueError):
        resolve_turn_on_brightness(None, fallback=0)
