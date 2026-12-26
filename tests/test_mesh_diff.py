"""Tests for SANlight Mesh re-import diff engine and German summary."""

from __future__ import annotations

from app.mesh_cdb import LampNode, MeshConfig, MeshGroup
from app.mesh_diff import MeshDiff, compute_mesh_diff, format_diff_summary_de


def _make_lamp(
    unicast_address: int,
    name: str,
    *,
    uuid: str | None = None,
    groups: list[int] | None = None,
) -> LampNode:
    return LampNode(
        uuid=uuid or f"00000000-0000-0000-0000-{unicast_address:012x}",
        name=name,
        unicast_address=unicast_address,
        device_key=f"{unicast_address:032X}",
        app_key_index=0,
        groups=groups if groups is not None else [0xC000],
    )


def _make_config(
    *,
    mesh_uuid: str = "11111111-2222-3333-4444-555555555555",
    lamps: list[LampNode],
    groups: list[MeshGroup],
) -> MeshConfig:
    return MeshConfig(
        mesh_uuid=mesh_uuid,
        mesh_name="SANlight Mesh",
        net_key="00112233445566778899AABBCCDDEEFF",
        net_key_index=0,
        app_key="FFEEDDCCBBAA99887766554433221100",
        app_key_index=0,
        suggested_client_address=0x5C00,
        lamps=lamps,
        groups=groups,
    )


def test_diff_detects_added_kept_and_removed_lamps_and_groups() -> None:
    lamp_2 = _make_lamp(0x0002, "SLD V4 2", groups=[0xC000, 0xC001])
    lamp_3 = _make_lamp(0x0003, "SLD V4 3", groups=[0xC000, 0xC002])
    lamp_4 = _make_lamp(0x0004, "SLD V4 4", groups=[0xC000, 0xC003])

    current = _make_config(
        lamps=[lamp_2, lamp_3],
        groups=[
            MeshGroup(name="1,44m2", address=0xC000, member_addresses=[0x0002, 0x0003]),
            MeshGroup(name="Bleibt Unverändert", address=0xC001, member_addresses=[0x0002]),
            MeshGroup(name="Entfernt", address=0xC002, member_addresses=[0x0003]),
        ],
    )
    candidate = _make_config(
        lamps=[lamp_2, lamp_4],
        groups=[
            MeshGroup(name="1,44m2", address=0xC000, member_addresses=[0x0002, 0x0004]),
            MeshGroup(name="Bleibt Unverändert", address=0xC001, member_addresses=[0x0002]),
            MeshGroup(name="Neu", address=0xC003, member_addresses=[0x0004]),
        ],
    )

    diff = compute_mesh_diff(current, candidate)

    assert isinstance(diff, MeshDiff)
    assert diff.same_mesh is True
    assert diff.added_lamps == [lamp_4]
    assert diff.kept_lamps == [lamp_2]
    assert diff.removed_lamps == [lamp_3]
    assert diff.added_groups == [
        MeshGroup(name="Neu", address=0xC003, member_addresses=[0x0004])
    ]
    assert diff.updated_groups == [
        MeshGroup(name="1,44m2", address=0xC000, member_addresses=[0x0002, 0x0004])
    ]
    assert diff.removed_groups == [
        MeshGroup(name="Entfernt", address=0xC002, member_addresses=[0x0003])
    ]


def test_diff_flags_different_mesh_uuid() -> None:
    lamp_2 = _make_lamp(0x0002, "SLD V4 2")
    current = _make_config(
        mesh_uuid="11111111-2222-3333-4444-555555555555",
        lamps=[lamp_2],
        groups=[MeshGroup(name="1,44m2", address=0xC000, member_addresses=[0x0002])],
    )
    candidate = _make_config(
        mesh_uuid="99999999-2222-3333-4444-555555555555",
        lamps=[lamp_2],
        groups=[MeshGroup(name="1,44m2", address=0xC000, member_addresses=[0x0002])],
    )

    diff = compute_mesh_diff(current, candidate)

    assert diff.same_mesh is False


def test_diff_treats_different_uuid_at_same_unicast_as_replaced() -> None:
    current_lamp = _make_lamp(
        0x0002, "SLD V4 2 Alt", uuid="00000000-0000-0000-0000-000000000002"
    )
    candidate_lamp = _make_lamp(
        0x0002, "SLD V4 2 Neu", uuid="AAAAAAAA-0000-0000-0000-000000000002"
    )
    current = _make_config(lamps=[current_lamp], groups=[])
    candidate = _make_config(lamps=[candidate_lamp], groups=[])

    diff = compute_mesh_diff(current, candidate)

    assert diff.kept_lamps == []
    assert diff.removed_lamps == [current_lamp]
    assert diff.added_lamps == [candidate_lamp]


def test_diff_detects_group_name_change_as_updated() -> None:
    lamp_2 = _make_lamp(0x0002, "SLD V4 2")
    current = _make_config(
        lamps=[lamp_2],
        groups=[MeshGroup(name="Zelt Alt", address=0xC000, member_addresses=[0x0002])],
    )
    candidate = _make_config(
        lamps=[lamp_2],
        groups=[MeshGroup(name="Zelt Neu", address=0xC000, member_addresses=[0x0002])],
    )

    diff = compute_mesh_diff(current, candidate)

    assert diff.updated_groups == [
        MeshGroup(name="Zelt Neu", address=0xC000, member_addresses=[0x0002])
    ]


def test_format_diff_summary_de_includes_counts_and_names() -> None:
    lamp_2 = _make_lamp(0x0002, "SLD V4 2")
    lamp_3 = _make_lamp(0x0003, "SLD V4 3")
    lamp_4 = _make_lamp(0x0004, "SLD V4 4")

    diff = MeshDiff(
        same_mesh=False,
        added_lamps=[lamp_4],
        kept_lamps=[lamp_2],
        removed_lamps=[lamp_3],
        added_groups=[
            MeshGroup(name="Neu", address=0xC003, member_addresses=[0x0004])
        ],
        updated_groups=[
            MeshGroup(name="1,44m2", address=0xC000, member_addresses=[0x0002, 0x0004])
        ],
        removed_groups=[
            MeshGroup(name="Alt", address=0xC002, member_addresses=[0x0003])
        ],
    )

    summary = format_diff_summary_de(diff)

    assert "Mesh-UUID" in summary or "anderes Mesh" in summary
    assert "Hinzugefügt (1)" in summary
    assert "Beibehalten (1)" in summary
    assert "Entfernt (1)" in summary
    assert "Aktualisiert (1)" in summary
    assert "SLD V4 4" in summary
    assert "SLD V4 2" in summary
    assert "SLD V4 3" in summary
    assert "1,44m2" in summary
    assert "Neu" in summary
    assert "Alt" in summary
