"""Dedicated USB Bluetooth adapter discovery and BlueZ Mesh D-Bus transport."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
import subprocess
import uuid

from dbus_fast import BusType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method

from app.config import PersistentStateStore, validate_dedicated_adapter
from app.mesh_cdb import MeshConfig

_LOGGER = logging.getLogger(__name__)

BLUEZ_MESH_SERVICE = "org.bluez.mesh"
BLUEZ_MESH_PATH = "/org/bluez/mesh"
BLUEZ_MESH_NETWORK_IFACE = "org.bluez.mesh.Network1"
BLUEZ_MESH_NODE_IFACE = "org.bluez.mesh.Node1"
BLUEZ_MESH_APP_IFACE = "org.bluez.mesh.Application1"
BLUEZ_MESH_ELEMENT_IFACE = "org.bluez.mesh.Element1"

APP_OBJECT_PATH = "/org/sanlight/mesh"
ELEMENT_OBJECT_PATH = "/org/sanlight/mesh/element0"

_HCICONFIG_HEADER_RE = re.compile(
    r"^(hci\d+):\s+Type:\s+\S+\s+Bus:\s+(\S+)", re.IGNORECASE
)
_HCICONFIG_ADDR_RE = re.compile(r"BD Address:\s+([0-9A-Fa-f:]{17})")


@dataclass(frozen=True)
class HciAdapterInfo:
    """Metadata describing a local Bluetooth HCI adapter."""

    name: str
    address: str
    bus: str
    is_usb: bool


def parse_hciconfig_output(output: str) -> list[HciAdapterInfo]:
    """Parse ``hciconfig`` text output into ``HciAdapterInfo`` records."""
    adapters: list[HciAdapterInfo] = []
    current_name: str | None = None
    current_bus: str | None = None
    current_addr: str = ""

    def _flush() -> None:
        if current_name is not None and current_bus is not None:
            bus_norm = current_bus.lower()
            adapters.append(
                HciAdapterInfo(
                    name=current_name,
                    address=current_addr,
                    bus=bus_norm,
                    is_usb=(bus_norm == "usb"),
                )
            )

    for raw_line in output.splitlines():
        line = raw_line.strip()
        header_match = _HCICONFIG_HEADER_RE.match(line)
        if header_match:
            _flush()
            current_name = header_match.group(1)
            current_bus = header_match.group(2).lower()
            current_addr = ""
            continue
        if current_name is not None:
            addr_match = _HCICONFIG_ADDR_RE.search(line)
            if addr_match:
                current_addr = addr_match.group(1).upper()

    _flush()
    return adapters


def _detect_sysfs_bus(hci_dir: Path) -> str:
    bus_file = hci_dir / "bus"
    if bus_file.is_file():
        return bus_file.read_text(encoding="utf-8").strip().lower()

    subsystem_link = hci_dir / "device" / "subsystem"
    if subsystem_link.exists() or subsystem_link.is_symlink():
        target_name = Path(os.path.realpath(subsystem_link)).name.lower()
        if target_name in {"serial", "platform", "tty"}:
            return "uart"
        return target_name

    uevent_file = hci_dir / "device" / "uevent"
    if uevent_file.is_file():
        content = uevent_file.read_text(encoding="utf-8", errors="ignore").lower()
        if "modalias=usb:" in content or "driver=btusb" in content:
            return "usb"
        if "modalias=sdio:" in content:
            return "sdio"

    device_link = hci_dir / "device"
    if device_link.exists() or device_link.is_symlink():
        resolved = os.path.realpath(device_link).lower()
        if "/usb" in resolved:
            return "usb"
        if "/sdio" in resolved or "/mmc" in resolved:
            return "sdio"
        if "/serial" in resolved or "/tty" in resolved or "/platform" in resolved:
            return "uart"

    return "unknown"


def _discover_sysfs_adapters(sysfs_root: Path) -> list[HciAdapterInfo]:
    if not sysfs_root.is_dir():
        return []

    adapters: list[HciAdapterInfo] = []
    for entry in sorted(sysfs_root.iterdir(), key=lambda p: p.name):
        if not entry.name.startswith("hci") or not entry.is_dir():
            continue
        address_file = entry / "address"
        address = (
            address_file.read_text(encoding="utf-8").strip().upper()
            if address_file.is_file()
            else ""
        )
        bus = _detect_sysfs_bus(entry)
        adapters.append(
            HciAdapterInfo(
                name=entry.name,
                address=address,
                bus=bus,
                is_usb=(bus == "usb"),
            )
        )
    return adapters


def list_dedicated_usb_adapters(
    sysfs_root: Path | str = Path("/sys/class/bluetooth"),
    hciconfig_output: str | None = None,
) -> list[HciAdapterInfo]:
    """Return available dedicated USB Bluetooth adapters, excluding ``hci0`` and non-USB."""
    if hciconfig_output is not None:
        raw_adapters = parse_hciconfig_output(hciconfig_output)
    else:
        raw_adapters = _discover_sysfs_adapters(Path(sysfs_root))
        if not raw_adapters and Path(sysfs_root) == Path("/sys/class/bluetooth"):
            try:
                proc = subprocess.run(
                    ["hciconfig"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout:
                    raw_adapters = parse_hciconfig_output(proc.stdout)
            except OSError:
                pass

    return sorted(
        (
            adapter
            for adapter in raw_adapters
            if adapter.name.lower() != "hci0" and adapter.is_usb
        ),
        key=lambda item: item.name,
    )


class _MeshApplication(ServiceInterface):
    """D-Bus ``org.bluez.mesh.Application1`` interface."""

    def __init__(self) -> None:
        super().__init__(BLUEZ_MESH_APP_IFACE)
        self.join_future: asyncio.Future[int] | None = None

    @dbus_property(access=PropertyAccess.READ)
    def CompanyID(self) -> "q":  # type: ignore[name-defined]
        return 0x0A8B

    @dbus_property(access=PropertyAccess.READ)
    def ProductID(self) -> "q":  # type: ignore[name-defined]
        return 0x0001

    @dbus_property(access=PropertyAccess.READ)
    def VersionID(self) -> "q":  # type: ignore[name-defined]
        return 0x0001

    @method()
    def JoinComplete(self, token: "t"):  # type: ignore[name-defined]
        if self.join_future is not None and not self.join_future.done():
            self.join_future.set_result(int(token))

    @method()
    def JoinFailed(self, reason: "s"):  # type: ignore[name-defined]
        if self.join_future is not None and not self.join_future.done():
            self.join_future.set_exception(RuntimeError(f"Mesh join failed: {reason}"))


class _MeshElement(ServiceInterface):
    """D-Bus ``org.bluez.mesh.Element1`` interface for vendor model 0x0A8B0001."""

    def __init__(
        self,
        on_message: Callable[[int, int, int, bytes], None],
    ) -> None:
        super().__init__(BLUEZ_MESH_ELEMENT_IFACE)
        self._on_message = on_message

    @dbus_property(access=PropertyAccess.READ)
    def Index(self) -> "y":  # type: ignore[name-defined]
        return 0

    @dbus_property(access=PropertyAccess.READ)
    def Models(self) -> "a(qa{sv})":  # type: ignore[name-defined]
        return []

    @dbus_property(access=PropertyAccess.READ)
    def VendorModels(self) -> "a(qqa{sv})":  # type: ignore[name-defined]
        return [[0x0A8B, 0x0001, {}]]

    @method()
    def MessageReceived(
        self,
        source: "q",  # type: ignore[name-defined]
        key_index: "q",  # type: ignore[name-defined]
        destination: "v",  # type: ignore[name-defined]
        data: "ay",  # type: ignore[name-defined]
    ):
        dst_value = destination.value if isinstance(destination, Variant) else destination
        dst_int = int(dst_value) if isinstance(dst_value, int) else 0
        self._on_message(int(source), int(key_index), dst_int, bytes(data))

    @method()
    def DevKeyMessageReceived(
        self,
        source: "q",  # type: ignore[name-defined]
        remote: "b",  # type: ignore[name-defined]
        net_index: "q",  # type: ignore[name-defined]
        data: "ay",  # type: ignore[name-defined]
    ):
        return None

    @method()
    def UpdateModelConfiguration(
        self,
        model_id: "q",  # type: ignore[name-defined]
        config: "a{sv}",  # type: ignore[name-defined]
    ):
        return None


def _encode_opcode(opcode: int) -> bytes:
    if opcode >= 0xC00000:
        return opcode.to_bytes(3, "big")
    if opcode >= 0x8000:
        return opcode.to_bytes(2, "big")
    return opcode.to_bytes(1, "big")


def _decode_opcode_and_payload(data: bytes) -> tuple[int, bytes] | None:
    if not data:
        return None
    first = data[0]
    if (first & 0xC0) == 0xC0:
        if len(data) < 3:
            return None
        return int.from_bytes(data[:3], "big"), data[3:]
    if (first & 0x80) == 0x80:
        if len(data) < 2:
            return None
        return int.from_bytes(data[:2], "big"), data[2:]
    return first, data[1:]


class BluezMeshTransport:
    """BlueZ Mesh (``org.bluez.mesh``) transport bound to a dedicated USB adapter."""

    def __init__(
        self,
        adapter: str,
        config: MeshConfig,
        client_address: int,
        state_store: PersistentStateStore,
    ) -> None:
        self.adapter = validate_dedicated_adapter(adapter)
        if isinstance(client_address, bool) or not (0x0001 <= client_address <= 0x7FFF):
            raise ValueError(
                f"Invalid client_address {client_address!r}; expected 0x0001..0x7FFF."
            )
        self._config = config
        self.client_address = client_address
        self._state_store = state_store

        self._message_callback: Callable[[int, int, bytes], None] | None = None
        self._bus: MessageBus | None = None
        self._node_iface: object | None = None
        self._element_path = ELEMENT_OBJECT_PATH
        self._app_iface = _MeshApplication()
        self._element_iface = _MeshElement(self.handle_message_received)

    def set_message_callback(
        self, cb: Callable[[int, int, bytes], None] | None
    ) -> None:
        """Register callback ``(src_address, opcode, payload)`` for incoming messages."""
        self._message_callback = cb

    def handle_message_received(
        self,
        source: int,
        key_index: int,
        destination: int,
        data: bytes,
    ) -> None:
        """Decode an incoming ``org.bluez.mesh.Element1.MessageReceived`` frame."""
        del key_index, destination
        parsed = _decode_opcode_and_payload(data)
        if parsed is None:
            _LOGGER.warning("Ignoring malformed mesh frame from 0x%04X: %r", source, data)
            return
        opcode, payload = parsed
        if self._message_callback is not None:
            self._message_callback(source, opcode, payload)

    async def start(self) -> None:
        """Connect to ``org.bluez.mesh`` on the system D-Bus and attach/import node."""
        self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self._bus.export(APP_OBJECT_PATH, self._app_iface)
        self._bus.export(ELEMENT_OBJECT_PATH, self._element_iface)

        introspection = await self._bus.introspect(BLUEZ_MESH_SERVICE, BLUEZ_MESH_PATH)
        proxy = self._bus.get_proxy_object(
            BLUEZ_MESH_SERVICE, BLUEZ_MESH_PATH, introspection
        )
        network = proxy.get_interface(BLUEZ_MESH_NETWORK_IFACE)

        state = self._state_store.load()
        token_path = self._state_store.data_dir / "bluez_mesh_token"
        node_path: str

        if token_path.is_file():
            token = int(token_path.read_text(encoding="utf-8").strip(), 16)
            node_path, _ = await network.call_attach(APP_OBJECT_PATH, token)
        else:
            loop = asyncio.get_running_loop()
            self._app_iface.join_future = loop.create_future()
            node_uuid = uuid.UUID(self._config.mesh_uuid).bytes
            dev_key = os.urandom(16)
            net_key = bytes.fromhex(self._config.net_key)
            await network.call_import(
                APP_OBJECT_PATH,
                node_uuid,
                dev_key,
                net_key,
                self._config.net_key_index,
                {"IvUpdate": Variant("b", False), "KeyRefresh": Variant("b", False)},
                state.iv_index,
                self.client_address,
            )
            token = await asyncio.wait_for(self._app_iface.join_future, timeout=10.0)
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(f"{token:016x}\n", encoding="utf-8")
            node_path, _ = await network.call_attach(APP_OBJECT_PATH, token)

        node_introspection = await self._bus.introspect(BLUEZ_MESH_SERVICE, node_path)
        node_proxy = self._bus.get_proxy_object(
            BLUEZ_MESH_SERVICE, node_path, node_introspection
        )
        self._node_iface = node_proxy.get_interface(BLUEZ_MESH_NODE_IFACE)

    async def stop(self) -> None:
        """Disconnect from the system D-Bus."""
        self._node_iface = None
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None

    async def send_vendor_message(
        self, dst: int, opcode: int, payload: bytes
    ) -> None:
        """Send a vendor model message to ``dst`` via ``org.bluez.mesh.Node1.Send``."""
        if self._node_iface is None:
            raise RuntimeError("BluezMeshTransport is not connected.")
        frame = _encode_opcode(opcode) + payload
        await self._node_iface.call_send(  # type: ignore[attr-defined]
            self._element_path,
            dst,
            self._config.app_key_index,
            {},
            frame,
        )
        self._state_store.next_seq_num()
