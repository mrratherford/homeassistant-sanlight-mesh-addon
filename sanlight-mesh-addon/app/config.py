"""Configuration validation and atomic persistent state store for /data/."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Any

STATE_FILENAME = "state.json"
MESH_JSON_FILENAME = "SANlightMesh.json"


@dataclass
class AppState:
    """Persisted add-on settings, mesh replay counters, and lamp brightness memory."""

    adapter: str | None = None
    client_unicast_address: int | None = None
    iv_index: int = 0
    seq_num: int = 0
    mesh_json_raw: str | None = None
    last_brightness_by_addr: dict[int, int] = field(default_factory=dict)


def validate_dedicated_adapter(adapter: str) -> str:
    """Validate that the selected Bluetooth adapter is a non-empty dedicated USB device.

    Internal ``hci0`` is reserved for Home Assistant and always rejected.
    """
    if not isinstance(adapter, str):
        raise ValueError("Bluetooth adapter must be a non-empty string.")
    cleaned = adapter.strip()
    if not cleaned:
        raise ValueError("Bluetooth adapter must not be empty.")
    if cleaned.lower() == "hci0":
        raise ValueError(
            "Internal Bluetooth adapter 'hci0' cannot be used; "
            "select a dedicated USB Bluetooth adapter (e.g. 'hci1')."
        )
    return cleaned


def _atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically via a same-directory temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


def _parse_int_key(key: Any) -> int:
    if isinstance(key, int) and not isinstance(key, bool):
        return key
    if isinstance(key, str):
        return int(key.strip(), 0)
    raise ValueError(f"Invalid address key in state file: {key!r}")


class PersistentStateStore:
    """Thread-safe, crash-safe state store backed by ``/data/``."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self._state_path = self.data_dir / STATE_FILENAME
        self._mesh_json_path = self.data_dir / MESH_JSON_FILENAME
        self._lock = threading.Lock()

    def load(self) -> AppState:
        """Load the persisted ``AppState`` or return clean defaults if unconfigured."""
        with self._lock:
            return self._load_unlocked()

    def save(self, state: AppState, *, allow_usb_hci0: bool = False) -> None:
        """Validate and atomically persist ``state`` to ``data_dir``."""
        allow_hci0 = allow_usb_hci0 or getattr(self, "_allow_usb_hci0", False)
        if state.adapter is not None:
            if allow_hci0:
                validated_adapter = state.adapter.strip()
                if not validated_adapter:
                    raise ValueError("Bluetooth adapter must not be empty.")
            else:
                validated_adapter = validate_dedicated_adapter(state.adapter)
        else:
            validated_adapter = None
        normalized = AppState(
            adapter=validated_adapter,
            client_unicast_address=state.client_unicast_address,
            iv_index=int(state.iv_index),
            seq_num=int(state.seq_num),
            mesh_json_raw=state.mesh_json_raw,
            last_brightness_by_addr={
                int(addr): int(pct)
                for addr, pct in state.last_brightness_by_addr.items()
            },
        )
        with self._lock:
            self._save_mesh_json_unlocked(normalized.mesh_json_raw)
            self._save_state_json_unlocked(normalized)

    def next_seq_num(self) -> int:
        """Allocate, atomically persist, and return the next Bluetooth Mesh SeqNum."""
        with self._lock:
            state = self._load_unlocked()
            state.seq_num += 1
            self._save_state_json_unlocked(state)
            return state.seq_num

    def _load_unlocked(self) -> AppState:
        raw_state: dict[str, Any] = {}
        if self._state_path.exists():
            raw_state = json.loads(self._state_path.read_text(encoding="utf-8"))

        mesh_json_raw: str | None = None
        if self._mesh_json_path.exists():
            mesh_json_raw = self._mesh_json_path.read_text(encoding="utf-8")
        elif isinstance(raw_state.get("mesh_json_raw"), str):
            mesh_json_raw = raw_state["mesh_json_raw"]

        raw_brightness = raw_state.get("last_brightness_by_addr") or {}
        last_brightness_by_addr = {
            _parse_int_key(addr): int(pct)
            for addr, pct in raw_brightness.items()
        }

        return AppState(
            adapter=raw_state.get("adapter"),
            client_unicast_address=raw_state.get("client_unicast_address"),
            iv_index=int(raw_state.get("iv_index", 0)),
            seq_num=int(raw_state.get("seq_num", 0)),
            mesh_json_raw=mesh_json_raw,
            last_brightness_by_addr=last_brightness_by_addr,
        )

    def _save_mesh_json_unlocked(self, mesh_json_raw: str | None) -> None:
        if mesh_json_raw is None:
            if self._mesh_json_path.exists():
                self._mesh_json_path.unlink()
            return

        if (
            self._mesh_json_path.exists()
            and self._mesh_json_path.read_text(encoding="utf-8") == mesh_json_raw
        ):
            return
        _atomic_write_text(self._mesh_json_path, mesh_json_raw)

    def _save_state_json_unlocked(self, state: AppState) -> None:
        payload = {
            "adapter": state.adapter,
            "client_unicast_address": state.client_unicast_address,
            "iv_index": state.iv_index,
            "seq_num": state.seq_num,
            "last_brightness_by_addr": {
                str(addr): pct
                for addr, pct in sorted(state.last_brightness_by_addr.items())
            },
        }
        _atomic_write_text(
            self._state_path,
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
        )
