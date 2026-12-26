"""Tests for SANlightMesh.json (CDB 1.0.1) parser."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.mesh_cdb import (
    LampNode,
    MeshConfig,
    MeshGroup,
    MeshParseError,
    parse_sanlight_mesh_json,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "sample_sanlight_mesh.json"


def _load_fixture_dict() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_parse_valid_cdb_extracts_lamps_and_groups() -> None:
    raw_json = FIXTURE_PATH.read_text(encoding="utf-8")

    config = parse_sanlight_mesh_json(raw_json)

    assert isinstance(config, MeshConfig)
    assert config.mesh_uuid == "11111111-2222-3333-4444-555555555555"
    assert config.mesh_name == "SANlight Mesh"
    assert config.net_key == "00112233445566778899AABBCCDDEEFF"
    assert config.net_key_index == 0
    assert config.app_key == "FFEEDDCCBBAA99887766554433221100"
    assert config.app_key_index == 0

    assert config.lamps == [
        LampNode(
            uuid="00000000-0000-0000-0000-000000000002",
            name="SLD V4 2",
            unicast_address=0x0002,
            device_key="0102030405060708090A0B0C0D0E0F10",
            app_key_index=0,
            groups=[0xC000],
        ),
        LampNode(
            uuid="00000000-0000-0000-0000-000000000003",
            name="SLD V4 3",
            unicast_address=0x0003,
            device_key="1112131415161718191A1B1C1D1E1F20",
            app_key_index=0,
            groups=[0xC000],
        ),
    ]

    assert config.groups == [
        MeshGroup(
            name="1,44m2",
            address=0xC000,
            member_addresses=[0x0002, 0x0003],
        )
    ]

    assert config.suggested_client_address is not None
    assert 0x5C00 <= config.suggested_client_address <= 0x5FFF
    assert config.suggested_client_address not in {0x2400, 0x0002, 0x0003}


@pytest.mark.parametrize(
    "payload",
    [
        "{not valid json",
        "[]",
        json.dumps({"appKeys": [{"index": 0, "key": "AA" * 16}], "nodes": []}),
        json.dumps({"netKeys": [{"index": 0, "key": "AA" * 16}], "nodes": []}),
        json.dumps(
            {
                "netKeys": [{"index": 0, "key": "AA" * 16}],
                "appKeys": [{"index": 0, "key": "BB" * 16}],
            }
        ),
        json.dumps(
            {
                "netKeys": [],
                "appKeys": [{"index": 0, "key": "BB" * 16}],
                "nodes": [],
            }
        ),
        json.dumps(
            {
                "netKeys": [{"index": 0, "key": "AA" * 16}],
                "appKeys": [],
                "nodes": [],
            }
        ),
    ],
)
def test_parse_invalid_json_raises_mesh_parse_error(payload: str) -> None:
    with pytest.raises(MeshParseError):
        parse_sanlight_mesh_json(payload)


def test_no_free_provisioner_returns_none_for_client_address() -> None:
    data = _load_fixture_dict()
    data["provisioners"] = []
    config = parse_sanlight_mesh_json(json.dumps(data))
    assert config.suggested_client_address is None

    # All addresses in the single remaining small range are occupied by nodes
    occupied_data = _load_fixture_dict()
    occupied_data["provisioners"] = [
        {
            "provisionerName": "SANlight Provisioner 1",
            "UUID": "AAAAAAAA-1111-1111-1111-000000000001",
            "allocatedUnicastRange": [
                {"lowAddress": "0002", "highAddress": "0003"}
            ],
        }
    ]
    occupied_config = parse_sanlight_mesh_json(json.dumps(occupied_data))
    assert occupied_config.suggested_client_address is None


def test_strips_whitespace_and_ignores_excluded_nodes() -> None:
    data = _load_fixture_dict()
    data["groups"][0]["name"] = "  1,44m2 \n"
    data["nodes"][1]["name"] = " SLD V4 2  "
    data["nodes"][2]["excluded"] = True

    config = parse_sanlight_mesh_json(json.dumps(data))

    assert [lamp.name for lamp in config.lamps] == ["SLD V4 2"]
    assert config.groups == [
        MeshGroup(name="1,44m2", address=0xC000, member_addresses=[0x0002])
    ]


def test_skips_occupied_addresses_in_highest_provisioner_range_and_matches_cid() -> None:
    data = _load_fixture_dict()
    data["nodes"].append(
        {
            "UUID": "AAAAAAAA-1111-1111-1111-000000000015",
            "name": "SANlight Provisioner 15",
            "deviceKey": "BB" * 16,
            "unicastAddress": "5C00",
            "cid": "0059",
            "elements": [{"index": 0, "models": [{"modelId": "0000"}]}],
            "excluded": False,
        }
    )
    # Lamp matched via cid == "0A8B" even without 0A8B0001 modelId
    data["nodes"].append(
        {
            "UUID": "00000000-0000-0000-0000-000000000004",
            "name": "SLD V4 4",
            "deviceKey": "22" * 16,
            "unicastAddress": "0004",
            "cid": "0A8B",
            "elements": [
                {
                    "index": 0,
                    "models": [{"modelId": "1000", "subscribe": ["C000"]}],
                }
            ],
            "excluded": False,
        }
    )

    config = parse_sanlight_mesh_json(json.dumps(data))

    assert config.suggested_client_address == 0x5C01
    assert [lamp.unicast_address for lamp in config.lamps] == [0x0002, 0x0003, 0x0004]
    assert config.groups[0].member_addresses == [0x0002, 0x0003, 0x0004]

