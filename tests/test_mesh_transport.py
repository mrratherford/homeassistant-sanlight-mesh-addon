"""Tests for dedicated USB Bluetooth adapter discovery and BluezMeshTransport."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.command_queue import MeshTransport
from app.config import PersistentStateStore
from app.mesh_cdb import LampNode, MeshConfig
from app.mesh_transport import (
    BluezMeshTransport,
    HciAdapterInfo,
    list_dedicated_usb_adapters,
)
from app.sanlight_protocol import OP_SET_BRIGHTNESS, OP_STATUS


def _sample_mesh_config() -> MeshConfig:
    return MeshConfig(
        mesh_uuid="11111111-2222-3333-4444-555555555555",
        mesh_name="SANlightMesh",
        net_key="0123456789ABCDEF0123456789ABCDEF",
        net_key_index=0,
        app_key="FEDCBA9876543210FEDCBA9876543210",
        app_key_index=0,
        suggested_client_address=0x5C00,
        lamps=[
            LampNode(
                uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                name="Lamp 1",
                unicast_address=0x0002,
                device_key="00112233445566778899AABBCCDDEEFF",
                app_key_index=0,
                groups=[0xC000],
            )
        ],
        groups=[],
    )


def test_list_dedicated_usb_adapters_from_sysfs_excludes_hci0_and_non_usb(
    tmp_path: Path,
) -> None:
    sysfs = tmp_path / "sys_class_bluetooth"

    hci0 = sysfs / "hci0"
    hci0.mkdir(parents=True)
    (hci0 / "address").write_text("DC:A6:32:12:34:56\n", encoding="utf-8")
    (hci0 / "bus").write_text("uart\n", encoding="utf-8")

    hci1 = sysfs / "hci1"
    hci1.mkdir(parents=True)
    (hci1 / "address").write_text("E8:48:B8:C8:20:00\n", encoding="utf-8")
    (hci1 / "bus").write_text("usb\n", encoding="utf-8")

    hci2 = sysfs / "hci2"
    hci2.mkdir(parents=True)
    (hci2 / "address").write_text("AA:BB:CC:DD:EE:FF\n", encoding="utf-8")
    (hci2 / "bus").write_text("sdio\n", encoding="utf-8")

    adapters = list_dedicated_usb_adapters(sysfs_root=sysfs)

    assert adapters == [
        HciAdapterInfo(
            name="hci1",
            address="E8:48:B8:C8:20:00",
            bus="usb",
            is_usb=True,
        )
    ]


def test_list_dedicated_usb_adapters_from_sysfs_device_subsystem_symlink(
    tmp_path: Path,
) -> None:
    sysfs = tmp_path / "sys_class_bluetooth"
    subsystems = tmp_path / "bus"
    (subsystems / "serial").mkdir(parents=True)
    (subsystems / "usb").mkdir(parents=True)

    hci0 = sysfs / "hci0"
    (hci0 / "device").mkdir(parents=True)
    (hci0 / "address").write_text("DC:A6:32:00:00:01\n", encoding="utf-8")
    (hci0 / "device" / "subsystem").symlink_to(subsystems / "serial")

    hci1 = sysfs / "hci1"
    (hci1 / "device").mkdir(parents=True)
    (hci1 / "address").write_text("E8:48:B8:C8:20:00\n", encoding="utf-8")
    (hci1 / "device" / "subsystem").symlink_to(subsystems / "usb")

    adapters = list_dedicated_usb_adapters(sysfs_root=sysfs)

    assert adapters == [
        HciAdapterInfo(
            name="hci1",
            address="E8:48:B8:C8:20:00",
            bus="usb",
            is_usb=True,
        )
    ]


def test_list_dedicated_usb_adapters_from_hciconfig_fixture() -> None:
    hciconfig_fixture = """\
hci1:\tType: Primary  Bus: USB
\tBD Address: E8:48:B8:C8:20:00  ACL MTU: 1021:6  SCO MTU: 255:12
\tUP RUNNING
\tRX bytes:1234 acl:0 sco:0 events:50 errors:0

hci0:\tType: Primary  Bus: UART
\tBD Address: DC:A6:32:12:34:56  ACL MTU: 1021:8  SCO MTU: 64:1
\tUP RUNNING
"""
    adapters = list_dedicated_usb_adapters(hciconfig_output=hciconfig_fixture)

    assert adapters == [
        HciAdapterInfo(
            name="hci1",
            address="E8:48:B8:C8:20:00",
            bus="usb",
            is_usb=True,
        )
    ]


@pytest.mark.parametrize("bad_adapter", ["hci0", " hci0 ", "HCI0", ""])
def test_bluez_mesh_transport_rejects_hci0_and_empty(
    tmp_path: Path, bad_adapter: str
) -> None:
    store = PersistentStateStore(tmp_path / "data")
    with pytest.raises(ValueError):
        BluezMeshTransport(
            adapter=bad_adapter,
            config=_sample_mesh_config(),
            client_address=0x5C00,
            state_store=store,
        )


def test_bluez_mesh_transport_implements_protocol_and_sends_and_receives(
    tmp_path: Path,
) -> None:
    import asyncio

    store = PersistentStateStore(tmp_path / "data")
    transport = BluezMeshTransport(
        adapter="hci1",
        config=_sample_mesh_config(),
        client_address=0x5C00,
        state_store=store,
    )
    assert isinstance(transport, MeshTransport)

    mock_node = MagicMock()
    mock_node.call_send = AsyncMock(return_value=None)
    transport._node_iface = mock_node  # noqa: SLF001

    received: list[tuple[int, int, bytes]] = []
    transport.set_message_callback(
        lambda src, opcode, payload: received.append((src, opcode, payload))
    )

    asyncio.run(transport.send_vendor_message(0x0002, OP_SET_BRIGHTNESS, bytes([50])))

    mock_node.call_send.assert_awaited_once()
    call_args = mock_node.call_send.call_args.args
    assert call_args[1] == 0x0002
    assert call_args[2] == 0
    assert call_args[4] == bytes([0xC1, 0x0A, 0x8B, 50])

    # Simulate incoming status frame via Element1 MessageReceived handler
    transport.handle_message_received(
        source=0x0002,
        key_index=0,
        destination=0x5C00,
        data=bytes([0xC3, 0x0A, 0x8B, 75]),
    )
    assert received == [(0x0002, OP_STATUS, bytes([75]))]
