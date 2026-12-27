"""Tests for the MQTT Auto-Discovery bridge (lamps, groups, diff sync, dimming)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.command_queue import LampRuntimeState
from app.config import AppState, PersistentStateStore
from app.mesh_cdb import LampNode, MeshConfig, MeshGroup
from app.mesh_diff import compute_mesh_diff
from app.mqtt_bridge import MqttBridge


class FakeMqttClient:
    """In-memory MQTT client stub recording all published messages."""

    def __init__(self) -> None:
        self.published: list[tuple[str, str, bool]] = []

    def publish(self, topic: str, payload: str, retain: bool = False) -> None:
        self.published.append((topic, payload, retain))

    def by_topic(self) -> dict[str, list[tuple[str, bool]]]:
        result: dict[str, list[tuple[str, bool]]] = {}
        for topic, payload, retain in self.published:
            result.setdefault(topic, []).append((payload, retain))
        return result


class FakeCommandQueue:
    """In-memory CommandQueue stub for MqttBridge unit tests."""

    def __init__(self, ack: bool = True) -> None:
        self.set_brightness = AsyncMock(return_value=ack)
        self.states: dict[int, LampRuntimeState] = {}

    def get_lamp_state(self, addr: int) -> LampRuntimeState:
        return self.states.setdefault(addr, LampRuntimeState(unicast_address=addr))


def _make_lamp(addr: int, name: str, groups: list[int] | None = None) -> LampNode:
    return LampNode(
        uuid=f"00000000-0000-0000-0000-{addr:012x}",
        name=name,
        unicast_address=addr,
        device_key="0" * 32,
        app_key_index=0,
        groups=groups or [],
    )


def _make_config(
    lamps: list[LampNode],
    groups: list[MeshGroup] | None = None,
    mesh_uuid: str = "11111111-1111-1111-1111-111111111111",
) -> MeshConfig:
    return MeshConfig(
        mesh_uuid=mesh_uuid,
        mesh_name="Growroom",
        net_key="0" * 32,
        net_key_index=0,
        app_key="1" * 32,
        app_key_index=0,
        suggested_client_address=0x0010,
        lamps=lamps,
        groups=groups or [],
    )


def test_publish_discovery_lamps_and_groups(tmp_path: Path) -> None:
    mqtt = FakeMqttClient()
    queue = FakeCommandQueue()
    store = PersistentStateStore(tmp_path)
    bridge = MqttBridge(mqtt, queue, store)

    lamp1 = _make_lamp(0x0001, "EVO 5 Links", groups=[0xC000])
    lamp2 = _make_lamp(0x0002, "EVO 5 Rechts", groups=[0xC000])
    group = MeshGroup(name="Blütezelt", address=0xC000, member_addresses=[0x0001, 0x0002])
    config = _make_config([lamp1, lamp2], [group])

    bridge.publish_discovery(config)

    topics = mqtt.by_topic()
    assert "homeassistant/light/sanlight_0001/config" in topics
    assert "homeassistant/light/sanlight_0002/config" in topics
    assert "homeassistant/light/sanlight_group_c000/config" in topics

    payload_str, retain = topics["homeassistant/light/sanlight_0001/config"][-1]
    assert retain is True
    payload = json.loads(payload_str)
    assert payload["name"] is None
    assert payload["device"]["name"] == "EVO 5 Links"
    assert payload["unique_id"] == "sanlight_0001"
    assert payload["schema"] == "json"
    assert payload["brightness"] is True
    assert payload["brightness_scale"] == 100
    assert payload["availability_topic"] == "sanlight/light/0001/availability"
    assert payload["state_topic"] == "sanlight/light/0001/state"
    assert payload["command_topic"] == "sanlight/light/0001/set"

    group_payload_str, group_retain = topics["homeassistant/light/sanlight_group_c000/config"][-1]
    assert group_retain is True
    group_payload = json.loads(group_payload_str)
    assert group_payload["name"] is None
    assert group_payload["device"]["name"] == "Blütezelt"
    assert group_payload["unique_id"] == "sanlight_group_c000"
    assert group_payload["brightness_scale"] == 100
    assert group_payload["availability_topic"] == "sanlight/group/c000/availability"

    assert "homeassistant/sensor/sanlight_0001/brightness/config" in topics
    sensor_payload_str, sensor_retain = topics[
        "homeassistant/sensor/sanlight_0001/brightness/config"
    ][-1]
    assert sensor_retain is True
    sensor_payload = json.loads(sensor_payload_str)
    assert sensor_payload["name"] == "Helligkeit"
    assert sensor_payload["value_template"] == "{{ value_json.brightness }} %"
    assert "unit_of_measurement" not in sensor_payload
    assert "state_class" not in sensor_payload
    assert sensor_payload["device"]["name"] == "EVO 5 Links"

    assert "homeassistant/sensor/sanlight_group_c000/brightness/config" in topics
    group_sensor_payload = json.loads(
        topics["homeassistant/sensor/sanlight_group_c000/brightness/config"][-1][0]
    )
    assert group_sensor_payload["name"] == "Helligkeit"
    assert group_sensor_payload["value_template"] == "{{ value_json.brightness }} %"
    assert "unit_of_measurement" not in group_sensor_payload
    assert "state_class" not in group_sensor_payload
    assert group_sensor_payload["device"]["name"] == "Blütezelt"


def test_apply_diff_keeps_existing_publishes_new_and_clears_removed(tmp_path: Path) -> None:
    mqtt = FakeMqttClient()
    queue = FakeCommandQueue()
    store = PersistentStateStore(tmp_path)
    bridge = MqttBridge(mqtt, queue, store)

    lamp_kept = _make_lamp(0x0001, "EVO 5 Links", groups=[0xC000])
    lamp_removed = _make_lamp(0x0002, "EVO 5 Alt", groups=[0xC001])
    group_kept = MeshGroup(name="Zelt A", address=0xC000, member_addresses=[0x0001])
    group_removed = MeshGroup(name="Zelt Alt", address=0xC001, member_addresses=[0x0002])
    old_config = _make_config([lamp_kept, lamp_removed], [group_kept, group_removed])

    bridge.publish_discovery(old_config)
    mqtt.published.clear()

    lamp_added = _make_lamp(0x0003, "EVO 5 Neu", groups=[0xC000, 0xC002])
    group_added = MeshGroup(name="Zelt Neu", address=0xC002, member_addresses=[0x0003])
    new_config = _make_config([lamp_kept, lamp_added], [group_kept, group_added])

    diff = compute_mesh_diff(old_config, new_config)
    bridge.apply_diff(diff, new_config)

    topics = mqtt.by_topic()
    # Kept lamp must NOT be republished or removed
    assert "homeassistant/light/sanlight_0001/config" not in topics
    # Kept unchanged group must NOT be republished or removed
    assert "homeassistant/light/sanlight_group_c000/config" not in topics

    # Added lamp & group must be published with retain=True
    assert "homeassistant/light/sanlight_0003/config" in topics
    added_payload, added_retain = topics["homeassistant/light/sanlight_0003/config"][-1]
    assert added_retain is True
    added_data = json.loads(added_payload)
    assert added_data["name"] is None
    assert added_data["device"]["name"] == "EVO 5 Neu"

    assert "homeassistant/light/sanlight_group_c002/config" in topics
    assert topics["homeassistant/light/sanlight_group_c002/config"][-1][1] is True

    # Removed lamp & group must receive empty retained payload ""
    assert topics["homeassistant/light/sanlight_0002/config"] == [("", True)]
    assert topics["homeassistant/light/sanlight_group_c001/config"] == [("", True)]


def test_publish_lamp_state(tmp_path: Path) -> None:
    mqtt = FakeMqttClient()
    queue = FakeCommandQueue()
    store = PersistentStateStore(tmp_path)
    bridge = MqttBridge(mqtt, queue, store)

    bridge.publish_lamp_state(0x0001, is_on=True, brightness=75, available=True)

    topics = mqtt.by_topic()
    assert topics["sanlight/light/0001/availability"] == [("online", True)]
    state_payload_str, state_retain = topics["sanlight/light/0001/state"][-1]
    assert state_retain is True
    assert json.loads(state_payload_str) == {"state": "ON", "brightness": 75}

    mqtt.published.clear()
    bridge.publish_lamp_state(0x0001, is_on=False, brightness=0, available=False)
    topics = mqtt.by_topic()
    assert topics["sanlight/light/0001/availability"] == [("offline", True)]
    assert json.loads(topics["sanlight/light/0001/state"][-1][0]) == {
        "state": "OFF",
        "brightness": 0,
    }


@pytest.mark.asyncio
async def test_handle_command_message_dimming_and_restore(tmp_path: Path) -> None:
    mqtt = FakeMqttClient()
    queue = FakeCommandQueue(ack=True)
    store = PersistentStateStore(tmp_path)
    store.save(AppState(last_brightness_by_addr={0x0001: 65}))
    bridge = MqttBridge(mqtt, queue, store)
    bridge.publish_discovery(_make_config([_make_lamp(0x0001, "EVO 5")]))
    mqtt.published.clear()

    # ON without brightness -> restores 65%
    await bridge.handle_command_message(
        "sanlight/light/0001/set", json.dumps({"state": "ON"})
    )
    queue.set_brightness.assert_awaited_with(0x0001, 65)
    assert json.loads(mqtt.by_topic()["sanlight/light/0001/state"][-1][0]) == {
        "state": "ON",
        "brightness": 65,
    }

    # ON with 1..20 -> clamps to 20% and updates stored brightness
    queue.set_brightness.reset_mock()
    await bridge.handle_command_message(
        "sanlight/light/0001/set", json.dumps({"state": "ON", "brightness": 10})
    )
    queue.set_brightness.assert_awaited_with(0x0001, 20)
    assert store.load().last_brightness_by_addr[0x0001] == 20

    # OFF -> sends 0% and keeps last_brightness_by_addr >= 20
    queue.set_brightness.reset_mock()
    await bridge.handle_command_message(
        "sanlight/light/0001/set", json.dumps({"state": "OFF"})
    )
    queue.set_brightness.assert_awaited_with(0x0001, 0)
    assert store.load().last_brightness_by_addr[0x0001] == 20
    assert json.loads(mqtt.by_topic()["sanlight/light/0001/state"][-1][0]) == {
        "state": "OFF",
        "brightness": 0,
    }

    # ON with brightness 0 -> sends 0%
    queue.set_brightness.reset_mock()
    await bridge.handle_command_message(
        "sanlight/light/0001/set", json.dumps({"state": "ON", "brightness": 0})
    )
    queue.set_brightness.assert_awaited_with(0x0001, 0)


@pytest.mark.asyncio
async def test_handle_command_message_on_without_history_uses_fallback_50(
    tmp_path: Path,
) -> None:
    mqtt = FakeMqttClient()
    queue = FakeCommandQueue(ack=True)
    store = PersistentStateStore(tmp_path)
    bridge = MqttBridge(mqtt, queue, store)
    bridge.publish_discovery(_make_lamp_config := _make_config([_make_lamp(0x0002, "EVO 5")]))

    await bridge.handle_command_message(
        "sanlight/light/0002/set", json.dumps({"state": "ON"})
    )
    queue.set_brightness.assert_awaited_with(0x0002, 50)
    assert store.load().last_brightness_by_addr[0x0002] == 50


@pytest.mark.asyncio
async def test_handle_group_command_message_controls_members(tmp_path: Path) -> None:
    mqtt = FakeMqttClient()
    queue = FakeCommandQueue(ack=True)
    store = PersistentStateStore(tmp_path)
    bridge = MqttBridge(mqtt, queue, store)

    lamp1 = _make_lamp(0x0001, "Links", groups=[0xC000])
    lamp2 = _make_lamp(0x0002, "Rechts", groups=[0xC000])
    group = MeshGroup(name="Zelt", address=0xC000, member_addresses=[0x0001, 0x0002])
    bridge.publish_discovery(_make_config([lamp1, lamp2], [group]))
    mqtt.published.clear()

    await bridge.handle_command_message(
        "sanlight/group/c000/set", json.dumps({"state": "ON", "brightness": 80})
    )
    assert queue.set_brightness.await_count == 2
    queue.set_brightness.assert_any_await(0x0001, 80)
    queue.set_brightness.assert_any_await(0x0002, 80)
    assert json.loads(mqtt.by_topic()["sanlight/group/c000/state"][-1][0]) == {
        "state": "ON",
        "brightness": 80,
    }


@pytest.mark.asyncio
async def test_failed_command_before_last_seen_does_not_publish_fabricated_off(
    tmp_path: Path,
) -> None:
    mqtt = FakeMqttClient()
    queue = FakeCommandQueue(ack=False)
    store = PersistentStateStore(tmp_path)
    bridge = MqttBridge(mqtt, queue, store)
    bridge.publish_discovery(_make_config([_make_lamp(0x0001, "EVO 5")]))
    mqtt.published.clear()

    # Initial missed command while still online -> neither state nor availability published
    await bridge.handle_command_message(
        "sanlight/light/0001/set", json.dumps({"state": "ON", "brightness": 60})
    )
    assert mqtt.published == []

    # Once offline (with last_seen still None) -> publish offline availability only, no OFF state
    queue.get_lamp_state(0x0001).online = False
    await bridge.handle_command_message(
        "sanlight/light/0001/set", json.dumps({"state": "ON", "brightness": 60})
    )
    topics = mqtt.by_topic()
    assert topics["sanlight/light/0001/availability"] == [("offline", True)]
    assert "sanlight/light/0001/state" not in topics


def test_sync_groups_for_lamp_publishes_group_online_and_average_brightness(
    tmp_path: Path,
) -> None:
    mqtt = FakeMqttClient()
    queue = FakeCommandQueue()
    store = PersistentStateStore(tmp_path)
    bridge = MqttBridge(mqtt, queue, store)

    lamp1 = _make_lamp(0x0001, "Links", groups=[0xC000])
    lamp2 = _make_lamp(0x0002, "Rechts", groups=[0xC000])
    group = MeshGroup(name="Zelt", address=0xC000, member_addresses=[0x0001, 0x0002])
    bridge.register_config(_make_config([lamp1, lamp2], [group]))

    queue.states[0x0001] = LampRuntimeState(
        unicast_address=0x0001, online=True, is_on=True, brightness=60, last_seen=1.0
    )
    queue.states[0x0002] = LampRuntimeState(
        unicast_address=0x0002, online=True, is_on=True, brightness=80, last_seen=1.0
    )

    bridge.publish_lamp_state(0x0001, is_on=True, brightness=60, available=True)

    topics = mqtt.by_topic()
    assert topics["sanlight/group/c000/availability"][-1] == ("online", True)
    assert json.loads(topics["sanlight/group/c000/state"][-1][0]) == {
        "state": "ON",
        "brightness": 70,
    }
