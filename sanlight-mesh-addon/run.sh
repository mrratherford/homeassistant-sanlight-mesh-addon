#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${SANLIGHT_DATA_DIR:-/data}"
MESH_STORAGE_DIR="${DATA_DIR}/bluetooth-mesh"
STATE_FILE="${DATA_DIR}/state.json"

mkdir -p "${DATA_DIR}" "${MESH_STORAGE_DIR}" /run/dbus

# Load kernel AF_ALG / AES crypto modules required by bluetooth-meshd.
if command -v modprobe >/dev/null 2>&1; then
  for mod in crypto_user algif_hash algif_skcipher algif_aead ecb cmac ccm; do
    if out="$(modprobe "${mod}" 2>&1)"; then
      echo "Loaded kernel module: ${mod}"
    else
      echo "Note: modprobe '${mod}' failed: ${out}"
    fi
  done
fi

# Verify AF_ALG ccm(aes) socket access (required by bluetooth-meshd).
python3 -c '
import socket
try:
    s = socket.socket(socket.AF_ALG, socket.SOCK_SEQPACKET, 0)
    s.bind(("aead", "ccm(aes)"))
    s.close()
    print("AF_ALG ccm(aes) self-test: OK")
except Exception as exc:
    print(f"AF_ALG ccm(aes) self-test: FAILED ({exc!r})")
'

if [[ ! -S /run/dbus/system_bus_socket ]]; then
  dbus-daemon --system --fork
fi

ADAPTER=""
if [[ -f "${STATE_FILE}" ]]; then
  ADAPTER="$(python3 -c '
import json, os, sys
from pathlib import Path

def is_usb_adapter(name: str) -> bool:
    hci_dir = Path("/sys/class/bluetooth") / name
    if not hci_dir.is_dir():
        return name.lower() != "hci0"
    bus_file = hci_dir / "bus"
    if bus_file.is_file():
        return bus_file.read_text(encoding="utf-8").strip().lower() == "usb"
    uevent_file = hci_dir / "device" / "uevent"
    if uevent_file.is_file():
        content = uevent_file.read_text(encoding="utf-8", errors="ignore").lower()
        if "modalias=usb:" in content or "driver=btusb" in content:
            return True
    device_link = hci_dir / "device"
    if device_link.exists() or device_link.is_symlink():
        return "/usb" in os.path.realpath(device_link).lower()
    return False

try:
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        data = json.load(fh)
    val = (data.get("adapter") or "").strip()
    if val and is_usb_adapter(val):
        print(val)
    elif val:
        print(f"Refusing to start bluetooth-meshd on non-USB adapter: {val}", file=sys.stderr)
except Exception:
    pass
' "${STATE_FILE}")"
fi

MESHD_PID=""
APP_PID=""

CLEANED_UP=0
cleanup() {
  if [[ "${CLEANED_UP}" -eq 1 ]]; then
    return
  fi
  CLEANED_UP=1
  if [[ -n "${APP_PID}" ]] && kill -0 "${APP_PID}" 2>/dev/null; then
    kill "${APP_PID}" 2>/dev/null || true
    wait "${APP_PID}" 2>/dev/null || true
  fi
  if [[ -n "${MESHD_PID}" ]] && kill -0 "${MESHD_PID}" 2>/dev/null; then
    kill "${MESHD_PID}" 2>/dev/null || true
    wait "${MESHD_PID}" 2>/dev/null || true
  fi
}

handle_signal() {
  cleanup
  exit 0
}

trap cleanup EXIT
trap handle_signal INT TERM

if [[ -n "${ADAPTER}" && "${ADAPTER}" =~ ^hci([0-9]+)$ ]]; then
  HCI_INDEX="${BASH_REMATCH[1]}"
  if [[ -n "${HCI_INDEX}" ]]; then
    hciconfig "hci${HCI_INDEX}" down 2>/dev/null || true
    MESHD_BIN="$(command -v bluetooth-meshd || echo /usr/lib/bluetooth/bluetooth-meshd)"
    MESHD_ARGS=(--nodetach --storage "${MESH_STORAGE_DIR}" --io "generic:${HCI_INDEX}")
    if [[ -f "${DATA_DIR}/options.json" ]] && python3 -c '
import json, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        sys.exit(0 if json.load(fh).get("log_level") == "debug" else 1)
except Exception:
    sys.exit(1)
' "${DATA_DIR}/options.json"; then
      MESHD_ARGS+=(--debug)
    fi
    "${MESHD_BIN}" "${MESHD_ARGS[@]}" &
    MESHD_PID=$!

    for _ in $(seq 1 50); do
      if python3 -c '
import asyncio, sys
from dbus_fast import BusType
from dbus_fast.aio import MessageBus

async def check() -> int:
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        intro = await bus.introspect("org.freedesktop.DBus", "/org/freedesktop/DBus")
        proxy = bus.get_proxy_object("org.freedesktop.DBus", "/org/freedesktop/DBus", intro)
        iface = proxy.get_interface("org.freedesktop.DBus")
        return 0 if await iface.call_name_has_owner("org.bluez.mesh") else 1
    finally:
        bus.disconnect()

sys.exit(asyncio.run(check()))
' 2>/dev/null; then
        break
      fi
      if ! kill -0 "${MESHD_PID}" 2>/dev/null; then
        echo "bluetooth-meshd exited unexpectedly" >&2
        exit 1
      fi
      sleep 0.2
    done
  fi
fi

python3 -m app.main &
APP_PID=$!
wait "${APP_PID}"
