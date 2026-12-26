"""Parser and metadata extractor for Bluetooth Mesh CDB 1.0.1 (SANlightMesh.json)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

SANLIGHT_COMPANY_ID = "0A8B"
SANLIGHT_VENDOR_MODEL_ID = "0A8B0001"
UNICAST_ADDR_MIN = 0x0001
UNICAST_ADDR_MAX = 0x7FFF
GROUP_ADDR_MIN = 0xC000
GROUP_ADDR_MAX = 0xFEFF


class MeshParseError(Exception):
    """Raised when a SANlightMesh.json payload is invalid or not a CDB 1.0.1 mesh."""


@dataclass(frozen=True)
class LampNode:
    """Represents a single provisioned SANlight lamp node in the mesh."""

    uuid: str
    name: str
    unicast_address: int
    device_key: str
    app_key_index: int
    groups: list[int]


@dataclass(frozen=True)
class MeshGroup:
    """Represents a Bluetooth Mesh group and its subscribed lamp unicast addresses."""

    name: str
    address: int
    member_addresses: list[int]


@dataclass(frozen=True)
class MeshConfig:
    """Extracted configuration and topology from a SANlightMesh.json CDB export."""

    mesh_uuid: str
    mesh_name: str
    net_key: str
    net_key_index: int
    app_key: str
    app_key_index: int
    suggested_client_address: int | None
    lamps: list[LampNode]
    groups: list[MeshGroup]


def _parse_hex_int(value: Any, field_name: str) -> int:
    if not isinstance(value, str) or not value.strip():
        raise MeshParseError(f"Missing or invalid hex string for '{field_name}'.")
    try:
        return int(value.strip(), 16)
    except ValueError as exc:
        raise MeshParseError(
            f"Invalid hexadecimal value {value!r} for '{field_name}'."
        ) from exc


def _require_str(mapping: dict[str, Any], key: str, context: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MeshParseError(f"Missing or invalid '{key}' in {context}.")
    return value.strip()


def _select_net_key(raw_net_keys: Any) -> tuple[str, int]:
    if not isinstance(raw_net_keys, list) or not raw_net_keys:
        raise MeshParseError("CDB JSON must contain a non-empty 'netKeys' list.")

    chosen: dict[str, Any] | None = None
    for entry in raw_net_keys:
        if not isinstance(entry, dict):
            raise MeshParseError("Each entry in 'netKeys' must be an object.")
        if chosen is None or entry.get("index") == 0:
            chosen = entry
            if entry.get("index") == 0:
                break

    assert chosen is not None
    key = _require_str(chosen, "key", "netKeys")
    index = chosen.get("index")
    if not isinstance(index, int) or isinstance(index, bool):
        raise MeshParseError("Missing or invalid 'index' in netKeys.")
    return key, index


def _select_app_key(raw_app_keys: Any, net_key_index: int) -> tuple[str, int]:
    if not isinstance(raw_app_keys, list) or not raw_app_keys:
        raise MeshParseError("CDB JSON must contain a non-empty 'appKeys' list.")

    chosen: dict[str, Any] | None = None
    for entry in raw_app_keys:
        if not isinstance(entry, dict):
            raise MeshParseError("Each entry in 'appKeys' must be an object.")
        if chosen is None:
            chosen = entry
        if entry.get("boundNetKey") == net_key_index and entry.get("index") == 0:
            chosen = entry
            break
        if entry.get("boundNetKey") == net_key_index and chosen.get("boundNetKey") != net_key_index:
            chosen = entry

    assert chosen is not None
    key = _require_str(chosen, "key", "appKeys")
    index = chosen.get("index")
    if not isinstance(index, int) or isinstance(index, bool):
        raise MeshParseError("Missing or invalid 'index' in appKeys.")
    return key, index


def _node_models(node: dict[str, Any]) -> list[dict[str, Any]]:
    elements = node.get("elements")
    if not isinstance(elements, list):
        return []
    models: list[dict[str, Any]] = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        el_models = element.get("models")
        if isinstance(el_models, list):
            for model in el_models:
                if isinstance(model, dict):
                    models.append(model)
    return models


def _is_lamp_node(node: dict[str, Any]) -> bool:
    cid = str(node.get("cid", "")).strip().upper()
    if cid == SANLIGHT_COMPANY_ID:
        return True
    return any(
        str(model.get("modelId", "")).strip().upper() == SANLIGHT_VENDOR_MODEL_ID
        for model in _node_models(node)
    )


def _extract_lamp_node(node: dict[str, Any], default_app_key_index: int) -> LampNode:
    uuid = _require_str(node, "UUID", "node")
    name = str(node.get("name", "")).strip()
    unicast_address = _parse_hex_int(node.get("unicastAddress"), "node.unicastAddress")
    device_key = _require_str(node, "deviceKey", "node")

    models = _node_models(node)
    vendor_models = [
        m
        for m in models
        if str(m.get("modelId", "")).strip().upper() == SANLIGHT_VENDOR_MODEL_ID
    ]
    source_models = vendor_models if vendor_models else models

    app_key_index: int | None = None
    for model in source_models:
        bind = model.get("bind")
        if isinstance(bind, list) and bind and isinstance(bind[0], int) and not isinstance(bind[0], bool):
            app_key_index = bind[0]
            break

    if app_key_index is None:
        node_app_keys = node.get("appKeys")
        if isinstance(node_app_keys, list):
            for entry in node_app_keys:
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("index"), int)
                    and not isinstance(entry.get("index"), bool)
                ):
                    app_key_index = entry["index"]
                    break

    if app_key_index is None:
        app_key_index = default_app_key_index

    groups: list[int] = []
    seen_groups: set[int] = set()
    for model in source_models:
        subscribe = model.get("subscribe")
        if not isinstance(subscribe, list):
            continue
        for raw_addr in subscribe:
            addr = _parse_hex_int(raw_addr, "model.subscribe")
            if GROUP_ADDR_MIN <= addr <= GROUP_ADDR_MAX and addr not in seen_groups:
                seen_groups.add(addr)
                groups.append(addr)

    return LampNode(
        uuid=uuid,
        name=name,
        unicast_address=unicast_address,
        device_key=device_key,
        app_key_index=app_key_index,
        groups=groups,
    )


def _collect_used_unicast_addresses(nodes: list[Any]) -> set[int]:
    used: set[int] = set()
    for node in nodes:
        if not isinstance(node, dict):
            raise MeshParseError("Each entry in 'nodes' must be an object.")
        base_addr = _parse_hex_int(node.get("unicastAddress"), "node.unicastAddress")
        elements = node.get("elements")
        element_count = len(elements) if isinstance(elements, list) and elements else 1
        for offset in range(element_count):
            used.add(base_addr + offset)
    return used


def _pick_suggested_client_address(
    raw_provisioners: Any, used_addresses: set[int]
) -> int | None:
    if raw_provisioners is None:
        return None
    if not isinstance(raw_provisioners, list):
        raise MeshParseError("'provisioners' must be a list when present.")

    candidate_ranges: list[tuple[bool, int, int]] = []
    for prov in raw_provisioners:
        if not isinstance(prov, dict):
            continue
        prov_name = str(prov.get("provisionerName", "")).strip().lower()
        is_sanlight = "sanlight provisioner" in prov_name
        ranges = prov.get("allocatedUnicastRange")
        if not isinstance(ranges, list):
            continue
        for rng in ranges:
            if not isinstance(rng, dict):
                continue
            low = _parse_hex_int(rng.get("lowAddress"), "allocatedUnicastRange.lowAddress")
            high = _parse_hex_int(rng.get("highAddress"), "allocatedUnicastRange.highAddress")
            low = max(low, UNICAST_ADDR_MIN)
            high = min(high, UNICAST_ADDR_MAX)
            if low <= high:
                candidate_ranges.append((is_sanlight, low, high))

    candidate_ranges.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)

    for _, low, high in candidate_ranges:
        for addr in range(low, high + 1):
            if addr not in used_addresses:
                return addr
    return None


def _build_groups(raw_groups: Any, lamps: list[LampNode]) -> list[MeshGroup]:
    if raw_groups is None:
        return []
    if not isinstance(raw_groups, list):
        raise MeshParseError("'groups' must be a list when present.")

    groups: list[MeshGroup] = []
    for entry in raw_groups:
        if not isinstance(entry, dict):
            raise MeshParseError("Each entry in 'groups' must be an object.")
        name = str(entry.get("name", "")).strip()
        address = _parse_hex_int(entry.get("address"), "group.address")
        members = [lamp.unicast_address for lamp in lamps if address in lamp.groups]
        groups.append(MeshGroup(name=name, address=address, member_addresses=members))
    return groups


def parse_sanlight_mesh_json(raw_json: str) -> MeshConfig:
    """Parse a Bluetooth Mesh CDB 1.0.1 JSON export from SANlight/nRF Mesh."""
    if not isinstance(raw_json, str):
        raise MeshParseError("Mesh JSON input must be a string.")
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise MeshParseError(f"Invalid JSON payload: {exc}") from exc

    if not isinstance(data, dict):
        raise MeshParseError("CDB JSON root must be a JSON object.")

    if "nodes" not in data or not isinstance(data["nodes"], list):
        raise MeshParseError("CDB JSON must contain a 'nodes' list.")

    net_key, net_key_index = _select_net_key(data.get("netKeys"))
    app_key, app_key_index = _select_app_key(data.get("appKeys"), net_key_index)

    raw_nodes: list[Any] = data["nodes"]
    used_addresses = _collect_used_unicast_addresses(raw_nodes)

    lamps: list[LampNode] = []
    for node in raw_nodes:
        if node.get("excluded", False):
            continue
        if _is_lamp_node(node):
            lamps.append(_extract_lamp_node(node, app_key_index))

    groups = _build_groups(data.get("groups"), lamps)
    suggested_client_address = _pick_suggested_client_address(
        data.get("provisioners"), used_addresses
    )

    mesh_uuid = str(data.get("meshUUID", "")).strip()
    mesh_name = str(data.get("meshName", "")).strip()

    return MeshConfig(
        mesh_uuid=mesh_uuid,
        mesh_name=mesh_name,
        net_key=net_key,
        net_key_index=net_key_index,
        app_key=app_key,
        app_key_index=app_key_index,
        suggested_client_address=suggested_client_address,
        lamps=lamps,
        groups=groups,
    )
