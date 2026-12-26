"""Diff engine and German preview formatting for SANlight Mesh re-imports."""

from __future__ import annotations

from dataclasses import dataclass

from app.mesh_cdb import LampNode, MeshConfig, MeshGroup


@dataclass(frozen=True)
class MeshDiff:
    """Comparison result between an active MeshConfig and a candidate re-import."""

    same_mesh: bool
    added_lamps: list[LampNode]
    kept_lamps: list[LampNode]
    removed_lamps: list[LampNode]
    added_groups: list[MeshGroup]
    updated_groups: list[MeshGroup]
    removed_groups: list[MeshGroup]


def _lamp_key(lamp: LampNode) -> tuple[int, str]:
    return (lamp.unicast_address, lamp.uuid.strip().casefold())


def _group_changed(current: MeshGroup, candidate: MeshGroup) -> bool:
    return (
        current.name != candidate.name
        or sorted(current.member_addresses) != sorted(candidate.member_addresses)
    )


def compute_mesh_diff(current: MeshConfig, candidate: MeshConfig) -> MeshDiff:
    """Compute lamp and group differences between the current and candidate mesh configs."""
    same_mesh = (
        current.mesh_uuid.strip().casefold()
        == candidate.mesh_uuid.strip().casefold()
    )

    current_lamps = {_lamp_key(lamp): lamp for lamp in current.lamps}
    candidate_lamps = {_lamp_key(lamp): lamp for lamp in candidate.lamps}

    added_lamps = [
        lamp for lamp in candidate.lamps if _lamp_key(lamp) not in current_lamps
    ]
    kept_lamps = [
        lamp for lamp in candidate.lamps if _lamp_key(lamp) in current_lamps
    ]
    removed_lamps = [
        lamp for lamp in current.lamps if _lamp_key(lamp) not in candidate_lamps
    ]

    current_groups = {group.address: group for group in current.groups}
    candidate_groups = {group.address: group for group in candidate.groups}

    added_groups = [
        group
        for group in candidate.groups
        if group.address not in current_groups
    ]
    updated_groups = [
        group
        for group in candidate.groups
        if group.address in current_groups
        and _group_changed(current_groups[group.address], group)
    ]
    removed_groups = [
        group
        for group in current.groups
        if group.address not in candidate_groups
    ]

    return MeshDiff(
        same_mesh=same_mesh,
        added_lamps=added_lamps,
        kept_lamps=kept_lamps,
        removed_lamps=removed_lamps,
        added_groups=added_groups,
        updated_groups=updated_groups,
        removed_groups=removed_groups,
    )


def _format_label(name: str, address: int) -> str:
    clean_name = name.strip()
    addr_hex = f"0x{address:04X}"
    return f"{clean_name} ({addr_hex})" if clean_name else addr_hex


def _format_section(title: str, entries: list[tuple[str, list[str]]]) -> list[str]:
    lines = [f"{title}:"]
    for label, items in entries:
        detail = ", ".join(items) if items else "keine"
        lines.append(f"- {label} ({len(items)}): {detail}")
    return lines


def format_diff_summary_de(diff: MeshDiff) -> str:
    """Render a concise German summary of pending mesh changes for user confirmation."""
    lines: list[str] = []
    if not diff.same_mesh:
        lines.append(
            "Warnung: Die hochgeladene Datei gehört zu einem anderen Mesh-Netzwerk (abweichende Mesh-UUID)."
        )

    lines.extend(
        _format_section(
            "Lampen",
            [
                (
                    "Hinzugefügt",
                    [
                        _format_label(lamp.name, lamp.unicast_address)
                        for lamp in diff.added_lamps
                    ],
                ),
                (
                    "Beibehalten",
                    [
                        _format_label(lamp.name, lamp.unicast_address)
                        for lamp in diff.kept_lamps
                    ],
                ),
                (
                    "Entfernt",
                    [
                        _format_label(lamp.name, lamp.unicast_address)
                        for lamp in diff.removed_lamps
                    ],
                ),
            ],
        )
    )
    lines.extend(
        _format_section(
            "Gruppen",
            [
                (
                    "Hinzugefügt",
                    [
                        _format_label(group.name, group.address)
                        for group in diff.added_groups
                    ],
                ),
                (
                    "Aktualisiert",
                    [
                        _format_label(group.name, group.address)
                        for group in diff.updated_groups
                    ],
                ),
                (
                    "Entfernt",
                    [
                        _format_label(group.name, group.address)
                        for group in diff.removed_groups
                    ],
                ),
            ],
        )
    )
    return "\n".join(lines)
