"""Tests for add-on options, Supervisor MQTT discovery, and AddonRuntime wiring."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.command_queue import LampRuntimeState
from app.main import AddonOptions, AddonRuntime, discover_mqtt_settings, load_addon_options
from app.mesh_cdb import parse_sanlight_mesh_json
from app.mesh_diff import compute_mesh_diff

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "sample_sanlight_mesh.json"


def test_load_addon_options_defaults_and_custom(tmp_path: Path) -> None:
    # Missing options.json -> defaults
    defaults = load_addon_options(tmp_path)
    assert defaults == AddonOptions(
        poll_interval_seconds=45,
        failure_threshold=3,
        default_turn_on_brightness=50,
        log_level="info",
    )

    # Custom values + clamping
    (tmp_path / "options.json").write_text(
        json.dumps(
            {
                "poll_interval_seconds": 5,
                "failure_threshold": 0,
                "default_turn_on_brightness": 75,
                "log_level": "DEBUG",
            }
        ),
        encoding="utf-8",
    )
    custom = load_addon_options(tmp_path)
    assert custom == AddonOptions(
        poll_interval_seconds=10,
        failure_threshold=1,
        default_turn_on_brightness=75,
        log_level="debug",
    )


@pytest.mark.asyncio
async def test_discover_mqtt_settings_supervisor_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Fallback when SUPERVISOR_TOKEN is absent
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setenv("MQTT_HOST", "mqtt.local")
    monkeypatch.setenv("MQTT_PORT", "1884")
    monkeypatch.setenv("MQTT_USERNAME", "user1")
    monkeypatch.setenv("MQTT_PASSWORD", "pass1")

    fallback = await discover_mqtt_settings()
    assert fallback.host == "mqtt.local"
    assert fallback.port == 1884
    assert fallback.username == "user1"
    assert fallback.password == "pass1"

    # Supervisor API discovery when SUPERVISOR_TOKEN is set
    monkeypatch.setenv("SUPERVISOR_TOKEN", "secret-token")

    fake_resp = AsyncMock()
    fake_resp.status = 200
    fake_resp.json = AsyncMock(
        return_value={
            "result": "ok",
            "data": {
                "host": "core-mosquitto",
                "port": 1883,
                "username": "addons",
                "password": "sv-password",
            },
        }
    )
    fake_get_cm = MagicMock()
    fake_get_cm.__aenter__ = AsyncMock(return_value=fake_resp)
    fake_get_cm.__aexit__ = AsyncMock(return_value=None)

    fake_session = MagicMock()
    fake_session.get = MagicMock(return_value=fake_get_cm)
    fake_session.__aenter__ = AsyncMock(return_value=fake_session)
    fake_session.__aexit__ = AsyncMock(return_value=None)

    with patch("app.main.aiohttp.ClientSession", return_value=fake_session):
        sv_settings = await discover_mqtt_settings()

    assert sv_settings.host == "core-mosquitto"
    assert sv_settings.port == 1883
    assert sv_settings.username == "addons"
    assert sv_settings.password == "sv-password"


@pytest.mark.asyncio
async def test_addon_runtime_wires_default_brightness_and_clears_token_on_mesh_change(
    tmp_path: Path,
) -> None:
    options = AddonOptions(default_turn_on_brightness=75)
    runtime = AddonRuntime(data_dir=tmp_path, options=options)
    runtime.mqtt_client = MagicMock()

    fake_transport = MagicMock()
    fake_transport.start = AsyncMock()
    fake_transport.stop = AsyncMock()
    fake_transport.set_message_callback = MagicMock()
    fake_transport.send_vendor_message = AsyncMock()

    raw_a = FIXTURE_PATH.read_text(encoding="utf-8")
    cfg_a = parse_sanlight_mesh_json(raw_a)

    with patch("app.main.BluezMeshTransport", return_value=fake_transport):
        await runtime.apply_setup("hci1", raw_a, cfg_a, 0x5C00)
        try:
            assert runtime.mqtt_bridge is not None
            assert runtime.mqtt_bridge._default_turn_on_brightness == 75

            # Simulate existing BlueZ Mesh token
            token_path = tmp_path / "bluez_mesh_token"
            token_path.write_text("0123456789abcdef\n", encoding="utf-8")

            # Re-import with same mesh UUID -> token must stay, no pipeline restart
            diff_same = compute_mesh_diff(cfg_a, cfg_a)
            assert diff_same.same_mesh is True
            runtime.mqtt_client.reset_mock()
            await runtime.apply_reimport(diff_same, cfg_a, raw_a)
            assert token_path.exists()
            assert fake_transport.stop.await_count == 0

            # Re-import with different mesh UUID -> token must be removed & pipeline restarted
            data_b = json.loads(raw_a)
            data_b["meshUUID"] = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            raw_b = json.dumps(data_b)
            cfg_b = parse_sanlight_mesh_json(raw_b)
            diff_other = compute_mesh_diff(cfg_a, cfg_b)
            assert diff_other.same_mesh is False

            await runtime.apply_reimport(diff_other, cfg_b, raw_b)
            assert not token_path.exists()
            assert fake_transport.stop.await_count == 1
            assert fake_transport.start.await_count == 2
            assert set(runtime.mqtt_bridge._groups_by_addr) == {
                g.address for g in cfg_b.groups
            }
            if cfg_b.groups:
                group = cfg_b.groups[0]
                fake_transport.send_vendor_message.reset_mock()
                await runtime.mqtt_bridge.handle_command_message(
                    f"sanlight/group/{group.address:04x}/set",
                    '{"state": "ON"}',
                )
                assert fake_transport.send_vendor_message.await_count >= len(
                    group.member_addresses
                )
        finally:
            await runtime._stop_mesh_pipeline()


@pytest.mark.asyncio
async def test_apply_setup_does_not_persist_state_when_pipeline_start_fails(
    tmp_path: Path,
) -> None:
    runtime = AddonRuntime(data_dir=tmp_path, options=AddonOptions())
    runtime.mqtt_client = MagicMock()

    failing_transport = MagicMock()
    failing_transport.start = AsyncMock(side_effect=RuntimeError("D-Bus unavailable"))
    failing_transport.stop = AsyncMock()

    raw_a = FIXTURE_PATH.read_text(encoding="utf-8")
    cfg_a = parse_sanlight_mesh_json(raw_a)

    with patch("app.main.BluezMeshTransport", return_value=failing_transport):
        with pytest.raises(RuntimeError, match="D-Bus unavailable"):
            await runtime.apply_setup("hci1", raw_a, cfg_a, 0x5C00)

    assert runtime.mesh_config is None
    saved = runtime.state_store.load()
    assert saved.adapter is None
    assert saved.mesh_json_raw is None
    assert saved.client_unicast_address is None


@pytest.mark.asyncio
async def test_polling_loop_skips_fabricated_off_when_last_seen_is_none(
    tmp_path: Path,
) -> None:
    runtime = AddonRuntime(
        data_dir=tmp_path,
        options=AddonOptions(poll_interval_seconds=10),
    )
    raw_a = FIXTURE_PATH.read_text(encoding="utf-8")
    cfg_a = parse_sanlight_mesh_json(raw_a)
    lamp_addr = cfg_a.lamps[0].unicast_address

    runtime.mesh_config = cfg_a
    runtime.command_queue = MagicMock()
    runtime.command_queue.poll_lamp = AsyncMock(return_value=None)
    lamp_state = LampRuntimeState(unicast_address=lamp_addr, online=True, last_seen=None)
    runtime.command_queue.get_lamp_state = MagicMock(return_value=lamp_state)
    runtime.mqtt_bridge = MagicMock()

    sleep_calls = 0

    async def _fake_sleep(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 1:
            lamp_state.online = False
            return
        raise asyncio.CancelledError

    with patch("app.main.asyncio.sleep", side_effect=_fake_sleep):
        with pytest.raises(asyncio.CancelledError):
            await runtime._polling_loop()

    runtime.mqtt_bridge.publish_lamp_state.assert_not_called()
    assert runtime.mqtt_bridge.publish_lamp_availability.call_count == len(cfg_a.lamps)
    for lamp in cfg_a.lamps:
        runtime.mqtt_bridge.publish_lamp_availability.assert_any_call(
            lamp.unicast_address, available=False
        )


@pytest.mark.asyncio
async def test_polling_loop_continues_after_transient_exception(
    tmp_path: Path,
) -> None:
    runtime = AddonRuntime(
        data_dir=tmp_path,
        options=AddonOptions(poll_interval_seconds=10),
    )
    raw_a = FIXTURE_PATH.read_text(encoding="utf-8")
    cfg_a = parse_sanlight_mesh_json(raw_a)

    runtime.mesh_config = cfg_a
    runtime.command_queue = MagicMock()
    runtime.command_queue.poll_lamp = AsyncMock(
        side_effect=[RuntimeError("transient"), None] + [None] * len(cfg_a.lamps)
    )
    runtime.command_queue.get_lamp_state = MagicMock(
        return_value=LampRuntimeState(
            unicast_address=cfg_a.lamps[0].unicast_address,
            online=True,
            last_seen=None,
        )
    )
    runtime.mqtt_bridge = MagicMock()

    sleep_calls = 0

    async def _fake_sleep(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls >= 2:
            raise asyncio.CancelledError

    with patch("app.main.asyncio.sleep", side_effect=_fake_sleep):
        with pytest.raises(asyncio.CancelledError):
            await runtime._polling_loop()

    assert sleep_calls == 2
    assert runtime.command_queue.poll_lamp.await_count >= 2
