"""Tests for HA Ingress Setup Wizard & Re-Import Web UI."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer
import pytest

from app.command_queue import CommandQueue
from app.config import AppState, PersistentStateStore
from app.mesh_cdb import MeshConfig, parse_sanlight_mesh_json
from app.mesh_diff import MeshDiff
from app.mesh_transport import HciAdapterInfo
from app.mqtt_bridge import MqttBridge
from app.web_ui import StagedReimport, create_web_app

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "sample_sanlight_mesh.json"


class _FakeTransport:
    def __init__(self) -> None:
        self._cb = None

    def set_message_callback(self, cb) -> None:
        self._cb = cb

    async def send_vendor_message(self, dst: int, opcode: int, payload: bytes) -> None:
        return None


class _FakeRuntime:
    """Minimal runtime stub for testing the Web UI routes."""

    def __init__(
        self,
        state_store: PersistentStateStore,
        adapters: list[HciAdapterInfo] | None = None,
    ) -> None:
        self.state_store = state_store
        self._adapters = adapters if adapters is not None else [
            HciAdapterInfo(
                name="hci1",
                address="00:1A:7D:DA:71:13",
                bus="usb",
                is_usb=True,
            )
        ]
        self.mesh_config: MeshConfig | None = None
        self.transport = _FakeTransport()
        self.command_queue = CommandQueue(self.transport)
        self.mqtt_client = MagicMock()
        self.mqtt_bridge = MqttBridge(
            mqtt_client=self.mqtt_client,
            command_queue=self.command_queue,
            state_store=self.state_store,
        )
        self.staged_reimport: StagedReimport | None = None
        self.pending_setup = None
        self.apply_setup_calls: list[tuple[str, int]] = []
        self.apply_reimport_calls: list[MeshDiff] = []

    def list_adapters(self) -> list[HciAdapterInfo]:
        return list(self._adapters)

    async def apply_setup(
        self,
        adapter: str,
        mesh_json_raw: str,
        mesh_config: MeshConfig,
        client_address: int,
    ) -> None:
        state = self.state_store.load()
        state.adapter = adapter
        state.mesh_json_raw = mesh_json_raw
        state.client_unicast_address = client_address
        self.state_store.save(state)
        self.mesh_config = mesh_config
        self.mqtt_bridge.publish_discovery(mesh_config)
        self.apply_setup_calls.append((adapter, client_address))

    async def apply_reimport(
        self,
        diff: MeshDiff,
        new_config: MeshConfig,
        new_raw: str,
    ) -> None:
        self.mqtt_bridge.apply_diff(diff, new_config)
        state = self.state_store.load()
        state.mesh_json_raw = new_raw
        self.state_store.save(state)
        self.mesh_config = new_config
        self.apply_reimport_calls.append(diff)


def _sample_json_without_free_provisioner() -> str:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    # Remove provisioners so suggested_client_address becomes None
    data["provisioners"] = []
    return json.dumps(data)


def _sample_json_with_extra_lamp() -> str:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    data["nodes"].append(
        {
            "UUID": "00000000-0000-0000-0000-000000000099",
            "name": "SLD V4 99",
            "unicastAddress": "0009",
            "deviceKey": "99999999999999999999999999999999",
            "excluded": False,
            "elements": [
                {
                    "index": 0,
                    "unicastAddress": "0009",
                    "models": [
                        {
                            "modelId": "0A8B0001",
                            "bind": [0],
                            "subscribe": ["C000"],
                        }
                    ],
                }
            ],
        }
    )
    return json.dumps(data)


@pytest.mark.asyncio
async def test_setup_rejects_hci0_and_invalid_json(tmp_path: Path) -> None:
    store = PersistentStateStore(tmp_path)
    runtime = _FakeRuntime(store)
    app = create_web_app(runtime)
    valid_json = FIXTURE_PATH.read_text(encoding="utf-8")

    async with TestClient(TestServer(app)) as client:
        # 1. Reject hci0
        form_hci0 = FormData()
        form_hci0.add_field("adapter", "hci0")
        form_hci0.add_field(
            "mesh_file",
            valid_json,
            filename="SANlightMesh.json",
            content_type="application/json",
        )
        resp = await client.post("/setup", data=form_hci0)
        assert resp.status == 400
        body = await resp.text()
        assert "hci0" in body
        assert store.load().adapter is None
        assert runtime.mesh_config is None

        # 2. Reject invalid JSON
        form_bad_json = FormData()
        form_bad_json.add_field("adapter", "hci1")
        form_bad_json.add_field(
            "mesh_file",
            "{not-valid-json",
            filename="SANlightMesh.json",
            content_type="application/json",
        )
        resp2 = await client.post("/setup", data=form_bad_json)
        assert resp2.status == 400
        body2 = await resp2.text()
        assert "SANlightMesh.json" in body2 or "ungültig" in body2.lower()
        assert store.load().adapter is None
        assert store.load().mesh_json_raw is None
        assert runtime.mesh_config is None


@pytest.mark.asyncio
async def test_setup_prompts_for_client_address_when_none_in_json(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path)
    runtime = _FakeRuntime(store)
    app = create_web_app(runtime)
    no_prov_json = _sample_json_without_free_provisioner()

    async with TestClient(TestServer(app)) as client:
        form = FormData()
        form.add_field("adapter", "hci1")
        form.add_field(
            "mesh_file",
            no_prov_json,
            filename="SANlightMesh.json",
            content_type="application/json",
        )
        resp = await client.post("/setup", data=form)
        assert resp.status == 200
        body = await resp.text()
        assert "Unicast-Adresse" in body
        assert 'name="client_address"' in body
        assert store.load().client_unicast_address is None
        assert runtime.mesh_config is None

        # Complete setup once client_address is provided
        form2 = FormData()
        form2.add_field("adapter", "hci1")
        form2.add_field("client_address", "0x5C01")
        resp2 = await client.post("/setup", data=form2)
        assert resp2.status == 200
        saved = store.load()
        assert saved.adapter == "hci1"
        assert saved.client_unicast_address == 0x5C01
        assert runtime.mesh_config is not None
        assert runtime.apply_setup_calls == [("hci1", 0x5C01)]


@pytest.mark.asyncio
async def test_reimport_preview_and_cancel_leaves_active_config_unchanged(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path)
    runtime = _FakeRuntime(store)
    initial_raw = FIXTURE_PATH.read_text(encoding="utf-8")
    initial_cfg = parse_sanlight_mesh_json(initial_raw)
    await runtime.apply_setup("hci1", initial_raw, initial_cfg, 0x5C00)
    runtime.mqtt_client.reset_mock()
    runtime.mqtt_bridge.apply_diff = MagicMock(wraps=runtime.mqtt_bridge.apply_diff)

    app = create_web_app(runtime)
    updated_raw = _sample_json_with_extra_lamp()

    async with TestClient(TestServer(app)) as client:
        form = FormData()
        form.add_field(
            "mesh_file",
            updated_raw,
            filename="SANlightMesh.json",
            content_type="application/json",
        )
        preview_resp = await client.post("/reimport/preview", data=form)
        assert preview_resp.status == 200
        preview_body = await preview_resp.text()
        assert "SLD V4 99" in preview_body
        assert "Hinzugefügt" in preview_body
        assert "./reimport/confirm" in preview_body
        assert "./reimport/cancel" in preview_body
        assert runtime.staged_reimport is not None
        assert runtime.mqtt_bridge.apply_diff.call_count == 0

        cancel_resp = await client.post("/reimport/cancel")
        assert cancel_resp.status == 200
        assert runtime.staged_reimport is None
        assert store.load().mesh_json_raw == initial_raw
        assert len(runtime.mesh_config.lamps) == len(initial_cfg.lamps)
        assert runtime.mqtt_bridge.apply_diff.call_count == 0
        assert runtime.apply_reimport_calls == []


@pytest.mark.asyncio
async def test_reimport_confirm_applies_diff_and_updates_mqtt(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path)
    runtime = _FakeRuntime(store)
    initial_raw = FIXTURE_PATH.read_text(encoding="utf-8")
    initial_cfg = parse_sanlight_mesh_json(initial_raw)
    await runtime.apply_setup("hci1", initial_raw, initial_cfg, 0x5C00)
    runtime.mqtt_bridge.apply_diff = MagicMock(wraps=runtime.mqtt_bridge.apply_diff)

    app = create_web_app(runtime)
    updated_raw = _sample_json_with_extra_lamp()

    async with TestClient(TestServer(app)) as client:
        form = FormData()
        form.add_field(
            "mesh_file",
            updated_raw,
            filename="SANlightMesh.json",
            content_type="application/json",
        )
        preview_resp = await client.post("/reimport/preview", data=form)
        assert preview_resp.status == 200
        assert runtime.mqtt_bridge.apply_diff.call_count == 0

        confirm_resp = await client.post("/reimport/confirm")
        assert confirm_resp.status == 200
        assert runtime.staged_reimport is None
        assert runtime.mqtt_bridge.apply_diff.call_count == 1
        assert store.load().mesh_json_raw == updated_raw
        assert any(lamp.unicast_address == 0x0009 for lamp in runtime.mesh_config.lamps)
        assert len(runtime.apply_reimport_calls) == 1


@pytest.mark.asyncio
async def test_reimport_endpoints_use_prg_redirect_to_root(tmp_path: Path) -> None:
    store = PersistentStateStore(tmp_path)
    runtime = _FakeRuntime(store)
    initial_raw = FIXTURE_PATH.read_text(encoding="utf-8")
    initial_cfg = parse_sanlight_mesh_json(initial_raw)
    await runtime.apply_setup("hci1", initial_raw, initial_cfg, 0x5C00)

    app = create_web_app(runtime)
    updated_raw = _sample_json_with_extra_lamp()

    async with TestClient(TestServer(app)) as client:
        form = FormData()
        form.add_field(
            "mesh_file",
            updated_raw,
            filename="SANlightMesh.json",
            content_type="application/json",
        )
        preview_resp = await client.post(
            "/reimport/preview", data=form, allow_redirects=False
        )
        assert preview_resp.status == 302
        assert preview_resp.headers["Location"] == "../"

        cancel_resp = await client.post("/reimport/cancel", allow_redirects=False)
        assert cancel_resp.status == 302
        assert cancel_resp.headers["Location"] == "../"

        form2 = FormData()
        form2.add_field(
            "mesh_file",
            updated_raw,
            filename="SANlightMesh.json",
            content_type="application/json",
        )
        await client.post("/reimport/preview", data=form2)
        confirm_resp = await client.post("/reimport/confirm", allow_redirects=False)
        assert confirm_resp.status == 302
        assert confirm_resp.headers["Location"] == "../"


@pytest.mark.asyncio
async def test_setup_error_keeps_json_and_explains_client_unicast_address(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path / "data")
    runtime = _FakeRuntime(store)

    async def _fail_invalid_args(*_args, **_kwargs) -> None:
        raise RuntimeError("Invalid arguments")

    runtime.apply_setup = _fail_invalid_args  # type: ignore[method-assign]
    app = create_web_app(runtime)
    raw_json = FIXTURE_PATH.read_text(encoding="utf-8")

    async with TestClient(TestServer(app)) as client:
        form = FormData()
        form.add_field("adapter", "hci1")
        form.add_field(
            "mesh_file",
            raw_json,
            filename="SANlightMesh_Test.json",
            content_type="application/json",
        )
        form.add_field("client_address", "0x5C09")
        resp = await client.post("/setup", data=form)
        body = await resp.text()

        assert resp.status == 500
        assert "Invalid arguments" not in body
        assert "Client-Unicast-Adresse" in body
        assert "einzigartig" in body.lower()
        assert "SANlightMesh_Test.json" in body
        assert 'value="0x5C09"' in body
        assert runtime.pending_setup is not None
        assert runtime.pending_setup.filename == "SANlightMesh_Test.json"


@pytest.mark.asyncio
async def test_switch_adapter_and_status_shows_decimal_and_hex_client_address(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path)
    adapters = [
        HciAdapterInfo(
            name="hci1",
            address="AA:BB:CC:DD:EE:FF",
            bus="usb",
            is_usb=True,
        ),
        HciAdapterInfo(
            name="hci2",
            address="D8:3A:DD:B3:F3:3B",
            bus="uart",
            is_usb=False,
        ),
    ]
    runtime = _FakeRuntime(store, adapters=adapters)
    initial_raw = FIXTURE_PATH.read_text(encoding="utf-8")
    initial_cfg = parse_sanlight_mesh_json(initial_raw)
    await runtime.apply_setup("hci1", initial_raw, initial_cfg, 21)
    runtime.apply_setup_calls.clear()

    app = create_web_app(runtime)
    async with TestClient(TestServer(app)) as client:
        index_resp = await client.get("/")
        assert index_resp.status == 200
        index_body = await index_resp.text()
        assert "21 (0x0015)" in index_body

        form = FormData()
        form.add_field("adapter", "hci2")
        switch_resp = await client.post("/adapter", data=form)
        assert switch_resp.status == 200
        switch_body = await switch_resp.text()
        assert "hci2" in switch_body
        assert runtime.apply_setup_calls == [("hci2", 21)]
        assert store.load().adapter == "hci2"
