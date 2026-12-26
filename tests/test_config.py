"""Tests for dedicated USB adapter validation and atomic persistent state."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.config import AppState, PersistentStateStore, validate_dedicated_adapter


@pytest.mark.parametrize("bad_adapter", ["", "   ", "hci0", " hci0 ", "HCI0"])
def test_validate_dedicated_adapter_rejects_hci0_and_empty(bad_adapter: str) -> None:
    with pytest.raises(ValueError):
        validate_dedicated_adapter(bad_adapter)


def test_validate_dedicated_adapter_accepts_usb_adapter() -> None:
    assert validate_dedicated_adapter("hci1") == "hci1"
    assert validate_dedicated_adapter(" hci2 ") == "hci2"


def test_state_store_loads_defaults_when_unconfigured(tmp_path: Path) -> None:
    store = PersistentStateStore(tmp_path / "data")

    state = store.load()

    assert state == AppState(
        adapter=None,
        client_unicast_address=None,
        iv_index=0,
        seq_num=0,
        mesh_json_raw=None,
        last_brightness_by_addr={},
    )


def test_state_store_persists_all_fields_across_reload(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    store = PersistentStateStore(data_dir)
    sample_mesh_json = '{"meshUUID": "11111111-2222-3333-4444-555555555555"}'

    saved = AppState(
        adapter="hci1",
        client_unicast_address=0x5C00,
        iv_index=7,
        seq_num=42,
        mesh_json_raw=sample_mesh_json,
        last_brightness_by_addr={0x0002: 65, 0x0003: 20},
    )
    store.save(saved)

    reloaded_store = PersistentStateStore(data_dir)
    reloaded = reloaded_store.load()

    assert reloaded.adapter == "hci1"
    assert reloaded.client_unicast_address == 0x5C00
    assert reloaded.iv_index == 7
    assert reloaded.seq_num == 42
    assert reloaded.mesh_json_raw == sample_mesh_json
    assert reloaded.last_brightness_by_addr == {0x0002: 65, 0x0003: 20}
    assert all(isinstance(k, int) for k in reloaded.last_brightness_by_addr)
    assert (data_dir / "SANlightMesh.json").read_text(
        encoding="utf-8"
    ) == sample_mesh_json


def test_state_store_next_seq_num_is_monotonic_and_persisted(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    store = PersistentStateStore(data_dir)

    assert store.next_seq_num() == 1
    assert store.next_seq_num() == 2

    reloaded = PersistentStateStore(data_dir)
    assert reloaded.load().seq_num == 2
    assert reloaded.next_seq_num() == 3


def test_state_store_save_rejects_hci0_without_corrupting_existing_state(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    store = PersistentStateStore(data_dir)
    store.save(AppState(adapter="hci1", seq_num=10))

    with pytest.raises(ValueError):
        store.save(AppState(adapter="hci0", seq_num=99))

    reloaded = store.load()
    assert reloaded.adapter == "hci1"
    assert reloaded.seq_num == 10


def test_state_store_save_is_atomic_on_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    store = PersistentStateStore(data_dir)
    store.save(AppState(adapter="hci1", iv_index=1, seq_num=5))

    def failing_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("simulated power loss")

    monkeypatch.setattr(os, "replace", failing_replace)

    with pytest.raises(OSError, match="simulated power loss"):
        store.save(AppState(adapter="hci1", iv_index=2, seq_num=99))

    monkeypatch.undo()

    reloaded = store.load()
    assert reloaded.iv_index == 1
    assert reloaded.seq_num == 5
    leftover_tmps = [p for p in data_dir.iterdir() if p.name.endswith(".tmp")]
    assert leftover_tmps == []
