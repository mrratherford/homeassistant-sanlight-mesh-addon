"""Home Assistant MQTT Auto-Discovery bridge for SANlight lamps and groups."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol, runtime_checkable

from app.command_queue import CommandQueue
from app.config import PersistentStateStore
from app.dimming import (
    DEFAULT_TURN_ON_BRIGHTNESS,
    normalize_brightness,
    resolve_turn_on_brightness,
)
from app.mesh_cdb import LampNode, MeshConfig, MeshGroup
from app.mesh_diff import MeshDiff

_LAMP_SET_TOPIC_RE = re.compile(r"^sanlight/light/([0-9a-fA-F]+)/set$")
_GROUP_SET_TOPIC_RE = re.compile(r"^sanlight/group/([0-9a-fA-F]+)/set$")


@runtime_checkable
class MqttClient(Protocol):
    """Minimal MQTT client interface required by MqttBridge."""

    def publish(self, topic: str, payload: str, retain: bool = False) -> Any:
        """Publish an MQTT message to ``topic``."""


def _hex_addr(addr: int) -> str:
    return f"{addr:04x}"


def _lamp_discovery_topic(addr: int) -> str:
    return f"homeassistant/light/sanlight_{_hex_addr(addr)}/config"


def _lamp_brightness_discovery_topic(addr: int) -> str:
    return f"homeassistant/sensor/sanlight_{_hex_addr(addr)}/brightness/config"


def _group_discovery_topic(addr: int) -> str:
    return f"homeassistant/light/sanlight_group_{_hex_addr(addr)}/config"


def _group_brightness_discovery_topic(addr: int) -> str:
    return f"homeassistant/sensor/sanlight_group_{_hex_addr(addr)}/brightness/config"


def _lamp_state_topic(addr: int) -> str:
    return f"sanlight/light/{_hex_addr(addr)}/state"


def _lamp_command_topic(addr: int) -> str:
    return f"sanlight/light/{_hex_addr(addr)}/set"


def _lamp_availability_topic(addr: int) -> str:
    return f"sanlight/light/{_hex_addr(addr)}/availability"


def _group_state_topic(addr: int) -> str:
    return f"sanlight/group/{_hex_addr(addr)}/state"


def _group_command_topic(addr: int) -> str:
    return f"sanlight/group/{_hex_addr(addr)}/set"


def _group_availability_topic(addr: int) -> str:
    return f"sanlight/group/{_hex_addr(addr)}/availability"


def _build_light_discovery_payload(
    *,
    name: str,
    unique_id: str,
    state_topic: str,
    command_topic: str,
    availability_topic: str,
    model: str,
) -> str:
    payload = {
        "name": name,
        "unique_id": unique_id,
        "schema": "json",
        "brightness": True,
        "brightness_scale": 100,
        "state_topic": state_topic,
        "command_topic": command_topic,
        "availability_topic": availability_topic,
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": {
            "identifiers": [unique_id],
            "name": name,
            "manufacturer": "SANlight",
            "model": model,
        },
    }
    return json.dumps(payload)


def _build_brightness_sensor_discovery_payload(
    *,
    device_name: str,
    device_unique_id: str,
    state_topic: str,
    availability_topic: str,
    model: str,
) -> str:
    # Omit unit_of_measurement and state_class so Home Assistant records every
    # dimming change in the Activity / Logbook feed instead of suppressing it as
    # a numeric measurement.
    payload = {
        "name": "Helligkeit",
        "unique_id": f"{device_unique_id}_brightness",
        "state_topic": state_topic,
        "value_template": "{{ value_json.brightness }} %",
        "icon": "mdi:brightness-percent",
        "availability_topic": availability_topic,
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": {
            "identifiers": [device_unique_id],
            "name": device_name,
            "manufacturer": "SANlight",
            "model": model,
        },
    }
    return json.dumps(payload)


def _parse_command_payload(payload: str) -> tuple[str | None, int | None]:
    """Parse an HA JSON light command payload (with plain ON/OFF fallback).

    Returns ``(state_str, explicit_brightness)`` or ``(None, None)`` if invalid.
    """
    text = payload.strip()
    if not text:
        return None, None

    upper = text.upper()
    if upper in {"ON", "OFF"}:
        return upper, None

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None, None

    if not isinstance(data, dict):
        return None, None

    raw_state = data.get("state")
    state_str: str | None = None
    if isinstance(raw_state, str):
        candidate = raw_state.strip().upper()
        if candidate in {"ON", "OFF"}:
            state_str = candidate

    raw_brightness = data.get("brightness")
    brightness: int | None = None
    if raw_brightness is not None and not isinstance(raw_brightness, bool):
        if isinstance(raw_brightness, (int, float)):
            brightness = int(round(raw_brightness))

    if state_str is None and brightness is None:
        return None, None
    return state_str, brightness


class MqttBridge:
    """Bridges SANlight Bluetooth Mesh lamps and groups to Home Assistant MQTT Discovery."""

    def __init__(
        self,
        mqtt_client: MqttClient,
        command_queue: CommandQueue,
        state_store: PersistentStateStore,
        default_turn_on_brightness: int = DEFAULT_TURN_ON_BRIGHTNESS,
    ) -> None:
        self._mqtt = mqtt_client
        self._command_queue = command_queue
        self._state_store = state_store
        self._default_turn_on_brightness = default_turn_on_brightness
        self._groups_by_addr: dict[int, MeshGroup] = {}

    def register_config(self, config: MeshConfig) -> None:
        """Register active mesh group topology without publishing MQTT discovery."""
        self._groups_by_addr = {
            group.address: group for group in config.groups
        }

    def _publish_lamp_discovery(self, lamp: LampNode) -> None:
        addr = lamp.unicast_address
        name = lamp.name or f"SANlight 0x{addr:04X}"
        unique_id = f"sanlight_{_hex_addr(addr)}"
        payload = _build_light_discovery_payload(
            name=name,
            unique_id=unique_id,
            state_topic=_lamp_state_topic(addr),
            command_topic=_lamp_command_topic(addr),
            availability_topic=_lamp_availability_topic(addr),
            model="EVO 5",
        )
        self._mqtt.publish(_lamp_discovery_topic(addr), payload, retain=True)
        sensor_payload = _build_brightness_sensor_discovery_payload(
            device_name=name,
            device_unique_id=unique_id,
            state_topic=_lamp_state_topic(addr),
            availability_topic=_lamp_availability_topic(addr),
            model="EVO 5",
        )
        self._mqtt.publish(
            _lamp_brightness_discovery_topic(addr), sensor_payload, retain=True
        )

    def _publish_group_discovery(self, group: MeshGroup) -> None:
        addr = group.address
        name = group.name or f"SANlight Group 0x{addr:04X}"
        unique_id = f"sanlight_group_{_hex_addr(addr)}"
        payload = _build_light_discovery_payload(
            name=name,
            unique_id=unique_id,
            state_topic=_group_state_topic(addr),
            command_topic=_group_command_topic(addr),
            availability_topic=_group_availability_topic(addr),
            model="EVO 5 Group",
        )
        self._mqtt.publish(_group_discovery_topic(addr), payload, retain=True)
        sensor_payload = _build_brightness_sensor_discovery_payload(
            device_name=name,
            device_unique_id=unique_id,
            state_topic=_group_state_topic(addr),
            availability_topic=_group_availability_topic(addr),
            model="EVO 5 Group",
        )
        self._mqtt.publish(
            _group_brightness_discovery_topic(addr), sensor_payload, retain=True
        )

    def publish_discovery(self, config: MeshConfig) -> None:
        """Publish Home Assistant MQTT Discovery configs for all lamps and groups."""
        self.register_config(config)
        for lamp in config.lamps:
            self._publish_lamp_discovery(lamp)
        for group in config.groups:
            self._publish_group_discovery(group)

    def apply_diff(self, diff: MeshDiff, new_config: MeshConfig) -> None:
        """Sync HA MQTT Discovery entities incrementally using ``diff``.

        Keeps existing entities untouched, publishes newly added (and updated group)
        entities, and clears removed entities with an empty retained payload ``""``.
        """
        self.register_config(new_config)

        for lamp in diff.added_lamps:
            self._publish_lamp_discovery(lamp)
        for lamp in diff.removed_lamps:
            self._mqtt.publish(
                _lamp_discovery_topic(lamp.unicast_address), "", retain=True
            )
            self._mqtt.publish(
                _lamp_brightness_discovery_topic(lamp.unicast_address), "", retain=True
            )

        for group in diff.added_groups:
            self._publish_group_discovery(group)
        for group in diff.updated_groups:
            self._publish_group_discovery(group)
        for group in diff.removed_groups:
            self._mqtt.publish(
                _group_discovery_topic(group.address), "", retain=True
            )
            self._mqtt.publish(
                _group_brightness_discovery_topic(group.address), "", retain=True
            )

    def _publish_entity_state(
        self,
        availability_topic: str,
        state_topic: str,
        is_on: bool,
        brightness: int,
        available: bool,
    ) -> None:
        self._mqtt.publish(
            availability_topic,
            "online" if available else "offline",
            retain=True,
        )
        payload = json.dumps(
            {
                "state": "ON" if is_on else "OFF",
                "brightness": brightness if is_on else 0,
            }
        )
        self._mqtt.publish(state_topic, payload, retain=True)

    def _sync_groups_for_lamp(self, lamp_addr: int) -> None:
        for group in self._groups_by_addr.values():
            if lamp_addr not in group.member_addresses:
                continue
            member_states = [
                self._command_queue.get_lamp_state(member_addr)
                for member_addr in group.member_addresses
            ]
            online_members = [s for s in member_states if s.online]
            if not online_members:
                if any(s.last_seen is not None for s in member_states):
                    self._publish_group_state(
                        group.address, is_on=False, brightness=0, available=False
                    )
                else:
                    self._mqtt.publish(
                        _group_availability_topic(group.address),
                        "offline",
                        retain=True,
                    )
                continue

            on_members = [s for s in online_members if s.is_on]
            if on_members:
                avg_brightness = round(
                    sum(s.brightness for s in on_members) / len(on_members)
                )
                self._publish_group_state(
                    group.address,
                    is_on=True,
                    brightness=avg_brightness,
                    available=True,
                )
            else:
                self._publish_group_state(
                    group.address, is_on=False, brightness=0, available=True
                )

    def publish_lamp_availability(self, addr: int, available: bool) -> None:
        """Publish only the availability topic for a single lamp."""
        self._mqtt.publish(
            _lamp_availability_topic(addr),
            "online" if available else "offline",
            retain=True,
        )
        self._sync_groups_for_lamp(addr)

    def publish_lamp_state(
        self, addr: int, is_on: bool, brightness: int, available: bool
    ) -> None:
        """Publish availability and JSON light state for a single lamp."""
        self._publish_entity_state(
            _lamp_availability_topic(addr),
            _lamp_state_topic(addr),
            is_on=is_on,
            brightness=brightness,
            available=available,
        )
        self._sync_groups_for_lamp(addr)

    def _publish_group_state(
        self, addr: int, is_on: bool, brightness: int, available: bool
    ) -> None:
        self._publish_entity_state(
            _group_availability_topic(addr),
            _group_state_topic(addr),
            is_on=is_on,
            brightness=brightness,
            available=available,
        )

    def _resolve_target_brightness(
        self, addr: int, state_str: str | None, explicit_brightness: int | None
    ) -> int:
        if state_str == "OFF":
            return 0
        if explicit_brightness is not None:
            return normalize_brightness(explicit_brightness)
        stored = self._state_store.load().last_brightness_by_addr.get(addr)
        return resolve_turn_on_brightness(
            stored, fallback=self._default_turn_on_brightness
        )

    def _persist_last_brightness(self, addr: int, brightness: int) -> None:
        if brightness <= 0:
            return
        state = self._state_store.load()
        if state.last_brightness_by_addr.get(addr) != brightness:
            state.last_brightness_by_addr[addr] = brightness
            self._state_store.save(state)

    async def _apply_lamp_command(
        self, addr: int, state_str: str | None, explicit_brightness: int | None
    ) -> tuple[bool, int]:
        target_pct = self._resolve_target_brightness(
            addr, state_str, explicit_brightness
        )
        ok = await self._command_queue.set_brightness(addr, target_pct)
        if ok:
            self._persist_last_brightness(addr, target_pct)
            self.publish_lamp_state(
                addr,
                is_on=target_pct > 0,
                brightness=target_pct,
                available=True,
            )
            return True, target_pct

        runtime = self._command_queue.get_lamp_state(addr)
        if runtime.last_seen is not None:
            self.publish_lamp_state(
                addr,
                is_on=runtime.is_on,
                brightness=runtime.brightness,
                available=runtime.online,
            )
        elif not runtime.online:
            self.publish_lamp_availability(addr, available=False)
        return False, target_pct

    async def handle_command_message(self, topic: str, payload: str) -> None:
        """Handle an incoming MQTT command message for a lamp or group."""
        state_str, explicit_brightness = _parse_command_payload(payload)
        if state_str is None and explicit_brightness is None:
            return

        lamp_match = _LAMP_SET_TOPIC_RE.match(topic)
        if lamp_match:
            addr = int(lamp_match.group(1), 16)
            await self._apply_lamp_command(addr, state_str, explicit_brightness)
            return

        group_match = _GROUP_SET_TOPIC_RE.match(topic)
        if group_match:
            group_addr = int(group_match.group(1), 16)
            group = self._groups_by_addr.get(group_addr)
            if group is None:
                return

            any_ok = False
            last_target = 0
            for member_addr in group.member_addresses:
                ok, target_pct = await self._apply_lamp_command(
                    member_addr, state_str, explicit_brightness
                )
                any_ok = any_ok or ok
                last_target = target_pct

            self._publish_group_state(
                group_addr,
                is_on=last_target > 0,
                brightness=last_target,
                available=any_ok or not group.member_addresses,
            )
