"""Tests for dedicated USB Bluetooth adapter discovery and BluezMeshTransport."""

from __future__ import annotations

from pathlib import Path
import struct
from unittest.mock import AsyncMock, MagicMock, patch

from dbus_fast import DBusError, ErrorType, Variant
import pytest

from app.command_queue import MeshTransport
from app.config import PersistentStateStore
from app.mesh_cdb import LampNode, MeshConfig
from app.mesh_transport import (
    APP_OBJECT_PATH,
    APP_ROOT_PATH,
    BLUEZ_MESH_APP_IFACE,
    BLUEZ_MESH_ELEMENT_IFACE,
    BLUEZ_MESH_MANAGEMENT_IFACE,
    BLUEZ_MESH_NETWORK_IFACE,
    BLUEZ_MESH_NODE_IFACE,
    DBUS_IFACE,
    DBUS_OBJECT_MANAGER_IFACE,
    ELEMENT_OBJECT_PATH,
    BluezMeshTransport,
    HciAdapterInfo,
    list_dedicated_usb_adapters,
    validate_usb_adapter,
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


def test_validate_usb_adapter_usb_and_onboard_rules() -> None:
    usb_adapters = [HciAdapterInfo("hci0", "AA:BB:CC:DD:EE:FF", "usb", True)]
    assert validate_usb_adapter("hci0", usb_adapters) == "hci0"

    uart_adapters = [HciAdapterInfo("hci1", "D8:3A:DD:B3:F3:3B", "uart", False)]
    with pytest.raises(ValueError):
        validate_usb_adapter("hci1", uart_adapters, allow_onboard=False)

    assert validate_usb_adapter("hci1", uart_adapters, allow_onboard=True) == "hci1"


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
    transport._config_timeout = 0.0  # noqa: SLF001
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
    assert call_args[4] == bytes([0xC6, 0x8B, 0x0A, 50])

    # Simulate incoming status frame via Element1 MessageReceived handler
    transport.handle_message_received(
        source=0x0002,
        key_index=0,
        destination=0x5C00,
        data=bytes([0xC9, 0x8B, 0x0A, 75]),
    )
    assert received == [(0x0002, OP_STATUS, bytes([75]))]


@pytest.mark.asyncio
async def test_bluez_mesh_transport_start_imports_app_key_exports_object_manager_and_stops(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path / "data")
    cfg = _sample_mesh_config()
    transport = BluezMeshTransport(
        adapter="hci1",
        config=cfg,
        client_address=0x5C00,
        state_store=store,
    )
    transport._config_timeout = 0.0  # noqa: SLF001

    # Verify ObjectManager payload directly
    managed = transport._object_manager_iface.get_managed_objects()  # noqa: SLF001
    assert APP_OBJECT_PATH in managed
    assert ELEMENT_OBJECT_PATH in managed
    assert BLUEZ_MESH_APP_IFACE in managed[APP_OBJECT_PATH]
    assert managed[APP_OBJECT_PATH][BLUEZ_MESH_APP_IFACE]["CompanyID"] == Variant("q", 0x0A8B)
    assert BLUEZ_MESH_ELEMENT_IFACE in managed[ELEMENT_OBJECT_PATH]
    assert managed[ELEMENT_OBJECT_PATH][BLUEZ_MESH_ELEMENT_IFACE]["VendorModels"] == Variant(
        "a(qqa{sv})", [[0x0A8B, 0x0001, {}]]
    )

    dbus_iface = MagicMock()
    dbus_iface.call_name_has_owner = AsyncMock(return_value=True)

    network_iface = MagicMock()

    async def _fake_import(*_args: object) -> None:
        assert transport._app_iface.join_future is not None  # noqa: SLF001
        transport._app_iface.join_future.set_result(0x123456789ABCDEF0)  # noqa: SLF001

    network_iface.call_import = AsyncMock(side_effect=_fake_import)
    network_iface.call_attach = AsyncMock(return_value=("/org/bluez/mesh/node0", []))

    node_iface = MagicMock()
    node_iface.call_dev_key_send = AsyncMock(return_value=None)
    management_iface = MagicMock()
    management_iface.call_import_subnet = AsyncMock(return_value=None)
    management_iface.call_import_app_key = AsyncMock(return_value=None)

    def _get_proxy_object(_service: str, path: str, _intro: object) -> MagicMock:
        proxy = MagicMock()
        if path == "/org/freedesktop/DBus":
            proxy.get_interface.return_value = dbus_iface
        elif path == "/org/bluez/mesh":
            proxy.get_interface.return_value = network_iface
        elif path == "/org/bluez/mesh/node0":
            proxy.get_interface.side_effect = lambda iface: (
                node_iface
                if iface == BLUEZ_MESH_NODE_IFACE
                else management_iface
            )
        return proxy

    mock_bus = MagicMock()
    mock_bus.connect = AsyncMock(return_value=mock_bus)
    mock_bus.introspect = AsyncMock(return_value=MagicMock())
    mock_bus.get_proxy_object = MagicMock(side_effect=_get_proxy_object)
    mock_bus.export = MagicMock()
    mock_bus.disconnect = MagicMock()

    with patch("app.mesh_transport.MessageBus", return_value=mock_bus):
        await transport.start()

    exported_ifaces = [
        (call.args[0], call.args[1].name) for call in mock_bus.export.call_args_list
    ]
    assert (APP_ROOT_PATH, DBUS_OBJECT_MANAGER_IFACE) in exported_ifaces
    assert (APP_OBJECT_PATH, BLUEZ_MESH_APP_IFACE) in exported_ifaces
    assert (ELEMENT_OBJECT_PATH, BLUEZ_MESH_ELEMENT_IFACE) in exported_ifaces

    network_iface.call_import.assert_awaited_once()
    network_iface.call_attach.assert_awaited_once_with(
        APP_ROOT_PATH, 0x123456789ABCDEF0
    )
    management_iface.call_import_app_key.assert_awaited_once_with(
        cfg.net_key_index,
        cfg.app_key_index,
        bytes.fromhex(cfg.app_key),
    )
    assert node_iface.call_dev_key_send.await_count == 2
    app_key_add_call = node_iface.call_dev_key_send.await_args_list[0].args
    assert app_key_add_call[:5] == (ELEMENT_OBJECT_PATH, 0x5C00, True, cfg.net_key_index, {})
    assert app_key_add_call[5][0] == 0x00
    assert app_key_add_call[5][4:] == bytes.fromhex(cfg.app_key)
    bind_call = node_iface.call_dev_key_send.await_args_list[1].args
    assert bind_call == (
        ELEMENT_OBJECT_PATH,
        0x5C00,
        True,
        cfg.net_key_index,
        {},
        bytes([0x80, 0x3D]) + struct.pack("<HHHH", 0x5C00, cfg.app_key_index, 0x0A8B, 0x0001),
    )
    assert (store.data_dir / "bluez_mesh_token").read_text(encoding="utf-8").strip() == "123456789abcdef0"

    await transport.stop()
    mock_bus.disconnect.assert_called_once()
    assert transport._node_iface is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_bluez_mesh_transport_start_attaches_existing_token_and_ignores_already_exists(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path / "data")
    store.data_dir.mkdir(parents=True, exist_ok=True)
    (store.data_dir / "bluez_mesh_token").write_text("0000000000000042\n", encoding="utf-8")

    transport = BluezMeshTransport(
        adapter="hci1",
        config=_sample_mesh_config(),
        client_address=0x5C00,
        state_store=store,
    )
    transport._config_timeout = 0.0  # noqa: SLF001

    dbus_iface = MagicMock()
    dbus_iface.call_name_has_owner = AsyncMock(return_value=True)

    network_iface = MagicMock()
    network_iface.call_import = AsyncMock()
    network_iface.call_attach = AsyncMock(return_value=("/org/bluez/mesh/node0", []))

    node_iface_2 = MagicMock()
    node_iface_2.call_dev_key_send = AsyncMock(
        side_effect=DBusError(
            ErrorType.FAILED,
            "AlreadyExists",
        )
    )
    management_iface = MagicMock()
    management_iface.call_import_subnet = AsyncMock(
        side_effect=DBusError(
            ErrorType.FAILED,
            "AlreadyExists",
        )
    )
    management_iface.call_import_app_key = AsyncMock(
        side_effect=DBusError(
            ErrorType.FAILED,
            "AlreadyExists",
        )
    )

    def _get_proxy_object(_service: str, path: str, _intro: object) -> MagicMock:
        proxy = MagicMock()
        if path == "/org/freedesktop/DBus":
            proxy.get_interface.return_value = dbus_iface
        elif path == "/org/bluez/mesh":
            proxy.get_interface.return_value = network_iface
        elif path == "/org/bluez/mesh/node0":
            proxy.get_interface.side_effect = lambda iface: (
                node_iface_2
                if iface == BLUEZ_MESH_NODE_IFACE
                else management_iface
            )
        return proxy

    mock_bus = MagicMock()
    mock_bus.connect = AsyncMock(return_value=mock_bus)
    mock_bus.introspect = AsyncMock(return_value=MagicMock())
    mock_bus.get_proxy_object = MagicMock(side_effect=_get_proxy_object)
    mock_bus.export = MagicMock()
    mock_bus.disconnect = MagicMock()

    with patch("app.mesh_transport.MessageBus", return_value=mock_bus):
        await transport.start()

    network_iface.call_import.assert_not_awaited()
    network_iface.call_attach.assert_awaited_once_with(APP_ROOT_PATH, 0x42)
    management_iface.call_import_app_key.assert_awaited_once()
    assert node_iface_2.call_dev_key_send.await_count == 2
    await transport.stop()


@pytest.mark.asyncio
async def test_bluez_mesh_transport_start_propagates_non_already_exists_dev_key_send_error(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path / "data")
    store.data_dir.mkdir(parents=True, exist_ok=True)
    (store.data_dir / "bluez_mesh_token").write_text("0000000000000042\n", encoding="utf-8")

    transport = BluezMeshTransport(
        adapter="hci1",
        config=_sample_mesh_config(),
        client_address=0x5C00,
        state_store=store,
    )
    transport._config_timeout = 0.0  # noqa: SLF001

    dbus_iface = MagicMock()
    dbus_iface.call_name_has_owner = AsyncMock(return_value=True)

    network_iface = MagicMock()
    network_iface.call_attach = AsyncMock(return_value=("/org/bluez/mesh/node0", []))

    node_iface = MagicMock()
    node_iface.call_dev_key_send = AsyncMock(
        side_effect=DBusError(
            ErrorType.FAILED,
            "org.bluez.mesh.Error.NotFound",
        )
    )
    management_iface = MagicMock()
    management_iface.call_import_subnet = AsyncMock(return_value=None)
    management_iface.call_import_app_key = AsyncMock(return_value=None)

    def _get_proxy_object(_service: str, path: str, _intro: object) -> MagicMock:
        proxy = MagicMock()
        if path == "/org/freedesktop/DBus":
            proxy.get_interface.return_value = dbus_iface
        elif path == "/org/bluez/mesh":
            proxy.get_interface.return_value = network_iface
        elif path == "/org/bluez/mesh/node0":
            proxy.get_interface.side_effect = lambda iface: (
                node_iface
                if iface == BLUEZ_MESH_NODE_IFACE
                else management_iface
            )
        return proxy

    mock_bus = MagicMock()
    mock_bus.connect = AsyncMock(return_value=mock_bus)
    mock_bus.introspect = AsyncMock(return_value=MagicMock())
    mock_bus.get_proxy_object = MagicMock(side_effect=_get_proxy_object)
    mock_bus.export = MagicMock()
    mock_bus.disconnect = MagicMock()

    with patch("app.mesh_transport.MessageBus", return_value=mock_bus):
        with pytest.raises(DBusError):
            await transport.start()

    await transport.stop()


@pytest.mark.asyncio
async def test_ensure_meshd_running_passes_storage_flag_not_config(
    tmp_path: Path,
) -> None:
    store = PersistentStateStore(tmp_path / "data")
    transport = BluezMeshTransport(
        adapter="hci1",
        config=_sample_mesh_config(),
        client_address=0x5C00,
        state_store=store,
    )
    transport._config_timeout = 0.0  # noqa: SLF001

    mock_bus = MagicMock()
    mock_down_proc = MagicMock()
    mock_down_proc.wait = AsyncMock(return_value=0)
    mock_meshd_proc = MagicMock()
    mock_meshd_proc.returncode = None

    with (
        patch.object(
            transport,
            "_is_bluez_mesh_available",
            AsyncMock(side_effect=[False, True]),
        ),
        patch(
            "app.mesh_transport.asyncio.create_subprocess_exec",
            AsyncMock(side_effect=[mock_down_proc, mock_meshd_proc]),
        ) as mock_exec,
    ):
        await transport._ensure_meshd_running(mock_bus)

    assert mock_exec.await_count == 2
    meshd_args = mock_exec.await_args_list[1].args
    assert "--storage" in meshd_args
    assert "--config" not in meshd_args
    storage_idx = meshd_args.index("--storage")
    assert meshd_args[storage_idx + 1] == str(store.data_dir / "bluetooth-mesh")
