# SANlight Evo 5 Bluetooth-Mesh HA Add-on Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a standalone Home Assistant OS Add-on with an Ingress Web UI that connects to a dedicated USB Bluetooth stick, bridges SANlight Evo 5 Bluetooth Mesh dimmers (`0A8B0001`) to Mosquitto MQTT Auto-Discovery, and supports guided setup plus diff-confirmed `SANlightMesh.json` re-imports.

**Architecture:** The add-on runs as an isolated Python 3.12 service inside a Home Assistant OS container with BlueZ Mesh bound exclusively to a user-selected USB Bluetooth adapter (`hci1`, never `hci0`). Mesh credentials, node names, and group memberships are parsed from an uploaded `SANlightMesh.json` (Bluetooth Mesh CDB 1.0.1), persisted in `/data/`, and exposed to Home Assistant via Mosquitto MQTT Auto-Discovery with a serialized retry queue and availability tracking.

**Tech Stack:** Python 3.12, `aiohttp` (Ingress Web UI), `paho-mqtt` / `aiomqtt` (MQTT Discovery), `dbus-fast` (BlueZ Mesh D-Bus), `pytest` + `pytest-asyncio` (tests), Docker + Home Assistant OS Add-on (`config.yaml`, `run.sh`).

**Spec:** `docs/superpowers/specs/2026-12-26-sanlight-mesh-addon-design.md`

## Global Constraints

- Runs as a **local Home Assistant OS Add-on** on Raspberry Pi 4 (`aarch64`, HA OS 18.5).
- **Dedicated USB Bluetooth stick required** (e.g., `hci1`, TP-Link UB500 `2357:0604`); internal `hci0` (`bcm43438-bt`) must never be used or shared.
- **No `SANlightMesh.json` or real keys in Git**; uploaded JSON and `IV Index` / `SeqNum` are persisted in `/data/`.
- **Dimmer Publication config untouched** (no `Config Client` writes to dimmers); App-Sync via passive listening + post-command read-back + configurable polling.
- **EVO 5 Dimming:** `0 %` / `OFF` = Off (`0 %`); `1 %`–`20 %` clamps to `20 %`; `21 %`–`100 %` = exact %; `ON` without brightness restores last known brightness (`>= 20 %`, fallback `50 %`).
- **Re-import diff & confirmation:** Re-uploading `SANlightMesh.json` previews added/kept/removed lamps & groups and applies only after user confirmation, keeping existing HA entities untouched, adding new ones, and removing stale local ones.

## Review Focus

- Corrupt or non-CDB `SANlightMesh.json` upload must return a clear validation error without disturbing the active running configuration (`Task 2`, `Task 8`).
- Missing free provisioner unicast address in `SANlightMesh.json` must return `None` and trigger a user prompt in Setup UI instead of crashing (`Task 2`, `Task 8`).
- Attempting to select internal `hci0` must be rejected by adapter validation (`Task 4`, `Task 7`).
- Powered-off/unplugged lamps must not stall the command queue for online lamps and must only become `offline` after `failure_threshold` (default `3`) consecutive failures (`Task 5`).
- Cancelling a re-import diff preview must leave all active MQTT entities and local config completely unchanged (`Task 3`, `Task 8`).

---

### Task 1: Repository, Git, Add-on Scaffolding & Test Environment

**Files:**
- Create: `.gitignore`
- Create: `repository.yaml`
- Create: `sanlight-mesh-addon/config.yaml`
- Create: `sanlight-mesh-addon/requirements.txt`
- Create: `sanlight-mesh-addon/app/__init__.py`
- Create: `tests/fixtures/sample_sanlight_mesh.json`

**Interfaces:**
- Produces: Git repository with `.venv` (`pytest`, `pytest-asyncio`, `aiohttp`, `paho-mqtt`, `dbus-fast`) and redacted CDB 1.0.1 test fixture `tests/fixtures/sample_sanlight_mesh.json`.

- [ ] **Step 1: Initialize git repository and `.gitignore`**

Create `.gitignore` ignoring `.venv/`, `__pycache__/`, `.pytest_cache/`, `data/`, `*.pyc`, and `**/SANlightMesh.json`, then run `git init`.

- [ ] **Step 2: Create HA Add-on repository and manifest files**

Create `repository.yaml` and `sanlight-mesh-addon/config.yaml` with `ingress: true`, `ingress_port: 8099`, `services: ["mqtt:need"]`, `host_dbus: true`, `privileged: ["NET_ADMIN", "SYS_ADMIN"]`, `udev: true`, `arch: ["aarch64", "amd64"]`, and configurable options (`poll_interval_seconds: 45`, `failure_threshold: 3`, `default_turn_on_brightness: 50`, `log_level: "info"`).

- [ ] **Step 3: Create `sanlight-mesh-addon/requirements.txt` and redacted test fixture `tests/fixtures/sample_sanlight_mesh.json`**

Include `aiohttp>=3.9`, `paho-mqtt>=2.1`, `dbus-fast>=2.21`, `pytest>=8.0`, `pytest-asyncio>=0.23` (or separate `requirements-dev.txt`). Create `tests/fixtures/sample_sanlight_mesh.json` matching Bluetooth Mesh CDB 1.0.1 with dummy hex keys, 2 SANlight nodes (`SLD V4 2` at `0002`, `SLD V4 3` at `0003`, `cid: "0A8B"`, model `0A8B0001`), 1 group (`1,44m2` at `C000`), and provisioners.

- [ ] **Step 4: Set up Python `.venv` and verify `pytest` runs**

Run: `python3 -m venv .venv && .venv/bin/pip install -r sanlight-mesh-addon/requirements.txt pytest pytest-asyncio && .venv/bin/pytest --version`
Expected: `pytest` version printed with exit code 0.

- [ ] **Step 5: Commit**

```bash
git add .gitignore repository.yaml sanlight-mesh-addon/config.yaml sanlight-mesh-addon/requirements.txt sanlight-mesh-addon/app/__init__.py tests/fixtures/sample_sanlight_mesh.json
git commit -m "chore: scaffold HA add-on structure and test environment"
```

---

### Task 2: `SANlightMesh.json` (CDB 1.0.1) Parser & Metadata Extractor

**Files:**
- Create: `sanlight-mesh-addon/app/mesh_cdb.py`
- Test: `tests/test_mesh_cdb.py`

**Interfaces:**
- Produces:
  - `LampNode(uuid: str, name: str, unicast_address: int, device_key: str, app_key_index: int, groups: list[int])`
  - `MeshGroup(name: str, address: int, member_addresses: list[int])`
  - `MeshConfig(mesh_uuid: str, mesh_name: str, net_key: str, net_key_index: int, app_key: str, app_key_index: int, suggested_client_address: int | None, lamps: list[LampNode], groups: list[MeshGroup])`
  - `parse_sanlight_mesh_json(raw_json: str) -> MeshConfig` (raises `MeshParseError` on invalid/non-CDB JSON)

- [ ] **Step 1: Write failing tests in `tests/test_mesh_cdb.py`**

Test:
1. `test_parse_valid_cdb_extracts_lamps_and_groups`: verifies `SLD V4 2` (`0x0002`), `SLD V4 3` (`0x0003`), group `1,44m2` (`0xC000`) with members `[0x0002, 0x0003]`, and `suggested_client_address` is a free provisioner address not used by any lamp.
2. `test_parse_invalid_json_raises_mesh_parse_error`: verifies corrupt JSON or missing `netKeys`/`appKeys`/`nodes` raises `MeshParseError`.
3. `test_no_free_provisioner_returns_none_for_client_address`: verifies `suggested_client_address is None` when `provisioners` is empty or all ranges are occupied.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_mesh_cdb.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.mesh_cdb'`.

- [ ] **Step 3: Implement `sanlight-mesh-addon/app/mesh_cdb.py`**

Parse CDB 1.0.1 JSON, filter lamp nodes (has element with model `0A8B0001` or `cid == "0A8B"`), strip whitespace on group/node names, map `subscribe` hex addresses to `MeshGroup.member_addresses`, and pick an unused provisioner unicast address (preferring highest `SANlight Provisioner` range).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_mesh_cdb.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add sanlight-mesh-addon/app/mesh_cdb.py tests/test_mesh_cdb.py
git commit -m "feat: add CDB 1.0.1 SANlightMesh.json parser"
```

---

### Task 3: Re-Import Diff Engine & Confirmation Staging

**Files:**
- Create: `sanlight-mesh-addon/app/mesh_diff.py`
- Test: `tests/test_mesh_diff.py`

**Interfaces:**
- Consumes: `MeshConfig`, `LampNode`, `MeshGroup` from `app.mesh_cdb`
- Produces:
  - `MeshDiff(same_mesh: bool, added_lamps: list[LampNode], kept_lamps: list[LampNode], removed_lamps: list[LampNode], added_groups: list[MeshGroup], updated_groups: list[MeshGroup], removed_groups: list[MeshGroup])`
  - `compute_mesh_diff(current: MeshConfig, candidate: MeshConfig) -> MeshDiff`
  - `format_diff_summary_de(diff: MeshDiff) -> str`

- [ ] **Step 1: Write failing tests in `tests/test_mesh_diff.py`**

Test:
1. `test_diff_detects_added_kept_and_removed_lamps_and_groups`: removing `0003`, keeping `0002`, adding `0004`, and updating group `C000` members.
2. `test_diff_flags_different_mesh_uuid`: `same_mesh is False` when `mesh_uuid` differs.
3. `test_format_diff_summary_de_includes_counts_and_names`: verifies German summary lists added/removed/kept counts and names.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_mesh_diff.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `sanlight-mesh-addon/app/mesh_diff.py`**

Match lamps by `unicast_address` (and `uuid`) and groups by `address`; detect member/name changes for `updated_groups`; render a concise German summary.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_mesh_diff.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add sanlight-mesh-addon/app/mesh_diff.py tests/test_mesh_diff.py
git commit -m "feat: add mesh re-import diff engine and German summary"
```

---

### Task 4: EVO 5 Dimming Rules & Persistent State (`/data/`)

**Files:**
- Create: `sanlight-mesh-addon/app/dimming.py`
- Create: `sanlight-mesh-addon/app/config.py`
- Test: `tests/test_dimming.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `normalize_brightness(pct: int) -> int` (`<=0 -> 0`, `1..20 -> 20`, `21..100 -> pct`, `>100 -> 100`)
  - `resolve_turn_on_brightness(last_brightness: int | None, fallback: int = 50) -> int`
  - `validate_dedicated_adapter(adapter: str) -> str` (raises `ValueError` if `adapter == "hci0"` or empty)
  - `PersistentStateStore(data_dir: Path)`: `load() -> AppState`, `save(state: AppState)`, `next_seq_num() -> int` (persists `adapter`, `client_unicast_address`, `iv_index`, `seq_num`, `mesh_json_raw`, `last_brightness_by_addr`)

- [ ] **Step 1: Write failing tests in `tests/test_dimming.py` and `tests/test_config.py`**

Test:
- `normalize_brightness`: `0 -> 0`, `1 -> 20`, `19 -> 20`, `20 -> 20`, `21 -> 21`, `100 -> 100`.
- `resolve_turn_on_brightness`: `None -> 50`, `0 -> 50`, `15 -> 20`, `70 -> 70`.
- `validate_dedicated_adapter`: `"hci0"` raises `ValueError`; `"hci1"` returns `"hci1"`.
- `PersistentStateStore`: persists `seq_num`, `iv_index`, `adapter`, and `mesh_json_raw` across reload.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_dimming.py tests/test_config.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `app/dimming.py` and `app/config.py`**

Use atomic write (`tempfile` + `os.replace`) in `PersistentStateStore.save` so power loss never corrupts `seq_num` or `SANlightMesh.json`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_dimming.py tests/test_config.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add sanlight-mesh-addon/app/dimming.py sanlight-mesh-addon/app/config.py tests/test_dimming.py tests/test_config.py
git commit -m "feat: add EVO 5 dimming rules and atomic persistent state"
```

---

### Task 5: SANlight Vendor Protocol (`0A8B0001`) & Serialized Command Queue

**Files:**
- Create: `sanlight-mesh-addon/app/sanlight_protocol.py`
- Create: `sanlight-mesh-addon/app/command_queue.py`
- Test: `tests/test_sanlight_protocol.py`
- Test: `tests/test_command_queue.py`

**Interfaces:**
- Produces:
  - `SanlightStatus(unicast_address: int, is_on: bool, brightness: int)`
  - `encode_set_brightness(brightness: int) -> tuple[int, bytes]` (returns `(opcode, payload)`)
  - `encode_get_status() -> tuple[int, bytes]`
  - `decode_status_message(src_address: int, opcode: int, payload: bytes) -> SanlightStatus | None`
  - `MeshTransport` (Protocol/ABC): `send_vendor_message(dst: int, opcode: int, payload: bytes) -> None`, `set_message_callback(cb)`
  - `CommandQueue(transport: MeshTransport, failure_threshold: int = 3, retry_count: int = 2, ack_timeout: float = 1.5)`: `set_brightness(addr: int, pct: int) -> bool`, `poll_lamp(addr: int) -> SanlightStatus | None`, `get_lamp_state(addr: int) -> LampRuntimeState`

- [ ] **Step 1: Write failing tests in `tests/test_sanlight_protocol.py` and `tests/test_command_queue.py`**

Test:
- Protocol roundtrip for `0 %` (off), `20 %`, `70 %`, `100 %`.
- `CommandQueue` serializes concurrent sends, retries on timeout, keeps lamp `online` on 1–2 transient misses, and marks `offline` only after `failure_threshold` (`3`) consecutive misses; marks `online` immediately when a status arrives; does not block other lamps when one lamp is unplugged.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_sanlight_protocol.py tests/test_command_queue.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `app/sanlight_protocol.py` and `app/command_queue.py`**

Verify/align vendor opcodes (`0x0A8B` company ID, `0x0A8B0001` model) with the `Nibbels/sanlight-mesh-mqtt-gateway` protocol structure and isolate all byte encoding in `sanlight_protocol.py`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_sanlight_protocol.py tests/test_command_queue.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add sanlight-mesh-addon/app/sanlight_protocol.py sanlight-mesh-addon/app/command_queue.py tests/test_sanlight_protocol.py tests/test_command_queue.py
git commit -m "feat: add SANlight vendor codec and serialized retry command queue"
```

---

### Task 6: MQTT Auto-Discovery Bridge (Lamps, Groups & Diff Sync)

**Files:**
- Create: `sanlight-mesh-addon/app/mqtt_bridge.py`
- Test: `tests/test_mqtt_bridge.py`

**Interfaces:**
- Consumes: `MeshConfig`, `MeshDiff`, `normalize_brightness`, `resolve_turn_on_brightness`, `CommandQueue`
- Produces:
  - `MqttBridge(mqtt_client, command_queue, state_store)`:
    - `publish_discovery(config: MeshConfig)` (creates `homeassistant/light/sanlight_<hex>/config` for lamps and `sanlight_group_<hex>` for groups)
    - `apply_diff(diff: MeshDiff, new_config: MeshConfig)` (keeps existing entities untouched, publishes new ones, publishes `""` retained to removed entity discovery topics)
    - `publish_lamp_state(addr: int, is_on: bool, brightness: int, available: bool)`
    - `handle_command_message(topic: str, payload: str)`

- [ ] **Step 1: Write failing tests in `tests/test_mqtt_bridge.py`**

Test:
- Discovery payload uses `brightness_scale: 100`, stable `unique_id`, node `name` from JSON, and `availability_topic`.
- `apply_diff` does **not** republish/remove `kept_lamps`, publishes `added_lamps`, and sends empty retained payload `""` for `removed_lamps` and `removed_groups`.
- MQTT `ON` without brightness restores last brightness (`>= 20`), `1–20` clamps to `20`, `0`/`OFF` sends `0`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_mqtt_bridge.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `sanlight-mesh-addon/app/mqtt_bridge.py`**

Use clean JSON payloads for HA MQTT `light` schema (`schema: "json"`, `brightness: true`, `brightness_scale: 100`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_mqtt_bridge.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add sanlight-mesh-addon/app/mqtt_bridge.py tests/test_mqtt_bridge.py
git commit -m "feat: add MQTT Auto-Discovery bridge with diff-based entity sync"
```

---

### Task 7: Dedicated USB Bluetooth Adapter Discovery, BlueZ Mesh Transport & Container

**Files:**
- Create: `sanlight-mesh-addon/app/mesh_transport.py`
- Create: `sanlight-mesh-addon/Dockerfile`
- Create: `sanlight-mesh-addon/run.sh`
- Test: `tests/test_mesh_transport.py`

**Interfaces:**
- Produces:
  - `HciAdapterInfo(name: str, address: str, bus: str, is_usb: bool)`
  - `list_dedicated_usb_adapters() -> list[HciAdapterInfo]` (filters out `hci0` / non-USB built-in adapters)
  - `BluezMeshTransport(adapter: str, config: MeshConfig, client_address: int, state_store: PersistentStateStore)` implementing `MeshTransport`

- [ ] **Step 1: Write failing tests in `tests/test_mesh_transport.py`**

Test:
- `list_dedicated_usb_adapters` parses `hciconfig` / `sysfs` fixture data, excludes `hci0` (`uart`/`sdio`), and returns `hci1` (`usb`, `E8:48:B8:C8:20:00`).
- `BluezMeshTransport` raises `ValueError` if initialized with `hci0`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_mesh_transport.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `app/mesh_transport.py`, `Dockerfile`, and `run.sh`**

Implement adapter discovery from `/sys/class/bluetooth/` + `BluezMeshTransport` via `dbus-fast` (`org.bluez.mesh`) bound to the selected USB adapter; build `Dockerfile` (Alpine/Debian with `bluez`, `bluez-mesh`, `python3`) and `run.sh`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_mesh_transport.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add sanlight-mesh-addon/app/mesh_transport.py sanlight-mesh-addon/Dockerfile sanlight-mesh-addon/run.sh tests/test_mesh_transport.py
git commit -m "feat: add USB Bluetooth adapter discovery, BlueZ Mesh transport, and Dockerfile"
```

---

### Task 8: HA Ingress Web UI & Service Wiring (`app/web_ui.py` & `app/main.py`)

**Files:**
- Create: `sanlight-mesh-addon/app/web_ui.py`
- Create: `sanlight-mesh-addon/app/main.py`
- Test: `tests/test_web_ui.py`

**Interfaces:**
- Consumes: `PersistentStateStore`, `list_dedicated_usb_adapters`, `parse_sanlight_mesh_json`, `compute_mesh_diff`, `format_diff_summary_de`, `MqttBridge`, `CommandQueue`
- Produces:
  - `create_web_app(runtime) -> aiohttp.web.Application` with routes:
    - `GET /`: Setup Wizard (if unconfigured) or Status + Re-Import page
    - `POST /setup`: saves chosen USB adapter, uploaded `SANlightMesh.json`, and client unicast address (prompted if `suggested_client_address is None`)
    - `POST /reimport/preview`: parses new JSON, stages `MeshDiff`, renders German diff preview with Confirm/Cancel
    - `POST /reimport/confirm`: applies staged diff to `MqttBridge` & `MeshConfig` and persists
    - `POST /reimport/cancel`: discards staged diff without modifying active state

- [ ] **Step 1: Write failing tests in `tests/test_web_ui.py`**

Test using `aiohttp` test client:
1. `test_setup_rejects_hci0_and_invalid_json`: returns HTTP 400 with German error, leaves state unconfigured.
2. `test_setup_prompts_for_client_address_when_none_in_json`: verifies response asks for unicast address when no free provisioner exists, and completes once provided.
3. `test_reimport_preview_and_cancel_leaves_active_config_unchanged`: staged diff is discarded on cancel.
4. `test_reimport_confirm_applies_diff_and_updates_mqtt`: confirms `MqttBridge.apply_diff` is called only after confirm.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_web_ui.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `app/web_ui.py` and `app/main.py`**

Keep UI clean, responsive HTML (compatible with HA Ingress relative paths `./setup`, `./reimport/preview`, `./reimport/confirm`, `./reimport/cancel`), and wire `main.py` with Supervisor MQTT discovery fallback + polling loop.

- [ ] **Step 4: Run full test suite**

Run: `.venv/bin/pytest -v`
Expected: All tests in `tests/` PASS.

- [ ] **Step 5: Commit**

```bash
git add sanlight-mesh-addon/app/web_ui.py sanlight-mesh-addon/app/main.py tests/test_web_ui.py
git commit -m "feat: add HA Ingress setup/re-import web UI and service entrypoint"
```
