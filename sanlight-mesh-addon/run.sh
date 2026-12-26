#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${SANLIGHT_DATA_DIR:-/data}"
MESH_STORAGE_DIR="${DATA_DIR}/bluetooth-mesh"
STATE_FILE="${DATA_DIR}/state.json"

mkdir -p "${DATA_DIR}" "${MESH_STORAGE_DIR}"

ADAPTER=""
if [[ -f "${STATE_FILE}" ]]; then
  ADAPTER="$(python3 -c '
import json, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        data = json.load(fh)
    val = (data.get("adapter") or "").strip()
    if val.lower() != "hci0":
        print(val)
except Exception:
    pass
' "${STATE_FILE}")"
fi

MESHD_PID=""
cleanup() {
  if [[ -n "${MESHD_PID}" ]] && kill -0 "${MESHD_PID}" 2>/dev/null; then
    kill "${MESHD_PID}" 2>/dev/null || true
    wait "${MESHD_PID}" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

if [[ -n "${ADAPTER}" && "${ADAPTER}" =~ ^hci([0-9]+)$ ]]; then
  HCI_INDEX="${BASH_REMATCH[1]}"
  if [[ "${HCI_INDEX}" != "0" ]]; then
    bluetooth-meshd --nodetach --config "${MESH_STORAGE_DIR}" --io "generic:${HCI_INDEX}" &
    MESHD_PID=$!
  fi
fi

exec python3 -m app.main
