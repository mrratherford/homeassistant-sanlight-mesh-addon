"""Dedicated USB Bluetooth adapter discovery and BlueZ Mesh D-Bus transport."""

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import uuid

from dbus_fast import BusType, DBusError, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method

from app.config import PersistentStateStore, validate_dedicated_adapter
from app.mesh_cdb import MeshConfig

_LOGGER = logging.getLogger(__name__)

DBUS_SERVICE = "org.freedesktop.DBus"
DBUS_PATH = "/org/freedesktop/DBus"
DBUS_IFACE = "org.freedesktop.DBus"
DBUS_OBJECT_MANAGER_IFACE = "org.freedesktop.DBus.ObjectManager"

BLUEZ_MESH_SERVICE = "org.bluez.mesh"
BLUEZ_MESH_PATH = "/org/bluez/mesh"
BLUEZ_MESH_NETWORK_IFACE = "org.bluez.mesh.Network1"
BLUEZ_MESH_NODE_IFACE = "org.bluez.mesh.Node1"
BLUEZ_MESH_MANAGEMENT_IFACE = "org.bluez.mesh.Management1"
BLUEZ_MESH_APP_IFACE = "org.bluez.mesh.Application1"
BLUEZ_MESH_ELEMENT_IFACE = "org.bluez.mesh.Element1"

APP_ROOT_PATH = "/org/sanlight/mesh"
APP_OBJECT_PATH = "/org/sanlight/mesh/application"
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


def validate_usb_adapter(
    adapter: str,
    all_adapters: list[HciAdapterInfo] | None = None,
    *,
    allow_onboard: bool = False,
) -> str:
    """Validate that ``adapter`` is a valid local Bluetooth adapter.

    When ``allow_onboard`` is ``True``, both USB and onboard adapters are
    permitted (for setups where Home Assistant uses the external USB dongle).
    """
    if not isinstance(adapter, str):
        raise ValueError("Bluetooth-Adapter darf nicht leer sein.")
    cleaned = adapter.strip()
    if not cleaned:
        raise ValueError("Bluetooth-Adapter darf nicht leer sein.")
    if not re.match(r"^hci\d+$", cleaned.lower()):
        raise ValueError(f"Ungültiger Bluetooth-Adapter-Name: {cleaned!r} (erwartet z. B. hci0 oder hci1).")

    if all_adapters:
        match = next(
            (a for a in all_adapters if a.name.lower() == cleaned.lower()),
            None,
        )
        if match is not None:
            if not match.is_usb and not allow_onboard:
                raise ValueError(
                    f"Interner Bluetooth-Adapter '{match.name}' "
                    f"({match.bus.upper()}) darf nur verwendet werden, wenn "
                    "die Option für interne Adapter aktiviert ist (HA sollte "
                    "dann einen anderen Adapter nutzen)."
                )
            return match.name

    return validate_dedicated_adapter(cleaned)


def list_all_bluetooth_adapters(
    sysfs_root: Path | str = Path("/sys/class/bluetooth"),
    hciconfig_output: str | None = None,
) -> list[HciAdapterInfo]:
    """Return all discovered local Bluetooth HCI adapters (USB and onboard)."""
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
    return sorted(raw_adapters, key=lambda item: item.name)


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


class _ObjectManager(ServiceInterface):
    """D-Bus ``org.freedesktop.DBus.ObjectManager`` interface for BlueZ Mesh."""

    def __init__(self, app_path: str, element_path: str) -> None:
        super().__init__(DBUS_OBJECT_MANAGER_IFACE)
        self._app_path = app_path
        self._element_path = element_path

    def get_managed_objects(self) -> dict[str, dict[str, dict[str, Variant]]]:
        """Return managed ``Application1`` and ``Element1`` objects and properties."""
        return {
            self._app_path: {
                BLUEZ_MESH_APP_IFACE: {
                    "CompanyID": Variant("q", 0x0A8B),
                    "ProductID": Variant("q", 0x0001),
                    "VersionID": Variant("q", 0x0001),
                }
            },
            self._element_path: {
                BLUEZ_MESH_ELEMENT_IFACE: {
                    "Index": Variant("y", 0),
                    "Models": Variant("a(qa{sv})", [[0x0001, {}]]),
                    "VendorModels": Variant("a(qqa{sv})", [[0x0A8B, 0x0001, {}]]),
                }
            },
        }

    @method()
    def GetManagedObjects(self) -> "a{oa{sa{sv}}}":  # type: ignore[name-defined]
        return self.get_managed_objects()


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
        on_dev_key_message: Callable[[int, bool, int, bytes], None] | None = None,
    ) -> None:
        super().__init__(BLUEZ_MESH_ELEMENT_IFACE)
        self._on_message = on_message
        self._on_dev_key_message = on_dev_key_message

    @dbus_property(access=PropertyAccess.READ)
    def Index(self) -> "y":  # type: ignore[name-defined]
        return 0

    @dbus_property(access=PropertyAccess.READ)
    def Models(self) -> "a(qa{sv})":  # type: ignore[name-defined]
        return [[0x0001, {}]]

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
        if self._on_dev_key_message is not None:
            self._on_dev_key_message(
                int(source), bool(remote), int(net_index), bytes(data)
            )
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
        op_byte = (opcode >> 16) & 0xFF
        cid = opcode & 0xFFFF
        return bytes([op_byte, cid & 0xFF, (cid >> 8) & 0xFF])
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
        cid = data[1] | (data[2] << 8)
        return (first << 16) | cid, data[3:]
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
        *,
        allow_usb_hci0: bool = False,
    ) -> None:
        self._allow_usb_hci0 = allow_usb_hci0
        if allow_usb_hci0:
            cleaned = adapter.strip() if isinstance(adapter, str) else ""
            if not re.match(r"^hci\d+$", cleaned.lower()):
                raise ValueError(f"Invalid Bluetooth adapter {adapter!r}.")
            self.adapter = cleaned
        else:
            self.adapter = validate_dedicated_adapter(adapter)
        if isinstance(client_address, bool) or not (0x0001 <= client_address <= 0x7FFF):
            raise ValueError(
                f"Invalid client_address {client_address!r}; expected 0x0001..0x7FFF."
            )
        self._config = config
        self.client_address = client_address
        self._state_store = state_store

        self._message_callback: Callable[[int, int, bytes], None] | None = None
        self._dev_key_waiters: dict[int, asyncio.Future[bytes]] = {}
        self._config_timeout: float = 3.0
        self._bus: MessageBus | None = None
        self._node_iface: object | None = None
        self._meshd_process: asyncio.subprocess.Process | None = None
        self._element_path = ELEMENT_OBJECT_PATH
        self._object_manager_iface = _ObjectManager(
            APP_OBJECT_PATH, ELEMENT_OBJECT_PATH
        )
        self._app_iface = _MeshApplication()
        self._element_iface = _MeshElement(
            self.handle_message_received,
            self.handle_dev_key_message_received,
        )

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
        parsed = _decode_opcode_and_payload(data)
        if parsed is None:
            _LOGGER.warning("Ignoring malformed mesh frame from 0x%04X: %r", source, data)
            return
        opcode, payload = parsed
        _LOGGER.info(
            "MessageReceived from 0x%04X (dst=0x%04X, key_idx=%d): opcode=0x%X payload=%s",
            source,
            destination,
            key_index,
            opcode,
            payload.hex(),
        )
        if self._message_callback is not None:
            self._message_callback(source, opcode, payload)

    def handle_dev_key_message_received(
        self,
        source: int,
        remote: bool,
        net_index: int,
        data: bytes,
    ) -> None:
        """Handle incoming ``org.bluez.mesh.Element1.DevKeyMessageReceived`` frames."""
        del remote, net_index
        parsed = _decode_opcode_and_payload(data)
        if parsed is None:
            _LOGGER.debug("Ignoring malformed DevKey message from 0x%04X: %r", source, data)
            return
        opcode, payload = parsed
        _LOGGER.info(
            "DevKeyMessageReceived from 0x%04X: opcode=0x%X payload=%s",
            source,
            opcode,
            payload.hex(),
        )
        waiter = self._dev_key_waiters.get(opcode)
        if waiter is not None and not waiter.done():
            waiter.set_result(payload)

    def _read_local_node_info(self) -> tuple[int | None, bytes | None]:
        mesh_storage = self._state_store.data_dir / "bluetooth-mesh"
        if not mesh_storage.is_dir():
            return None, None
        for node_json in sorted(mesh_storage.glob("*/node.json")):
            try:
                data = json.loads(node_json.read_text(encoding="utf-8"))
                raw_addr = data.get("unicastAddress")
                addr: int | None = None
                if isinstance(raw_addr, str) and raw_addr.strip():
                    addr = int(raw_addr.strip(), 16)
                elif isinstance(raw_addr, int) and not isinstance(raw_addr, bool):
                    addr = raw_addr
                raw_dev_key = data.get("deviceKey")
                dev_key: bytes | None = None
                if isinstance(raw_dev_key, str) and len(raw_dev_key.strip()) == 32:
                    dev_key = bytes.fromhex(raw_dev_key.strip())
                if addr is not None or dev_key is not None:
                    return addr, dev_key
            except Exception:
                continue
        return None, None

    def _read_local_node_unicast_address(self) -> int | None:
        addr, _ = self._read_local_node_info()
        return addr

    async def _send_local_config_and_wait(
        self,
        description: str,
        send_coro: Callable[[], object],
        expected_status_opcode: int,
    ) -> None:
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[bytes] = loop.create_future()
        self._dev_key_waiters[expected_status_opcode] = waiter
        try:
            await send_coro()  # type: ignore[misc]
        except DBusError as exc:
            self._dev_key_waiters.pop(expected_status_opcode, None)
            if (
                exc.type != "org.bluez.mesh.Error.AlreadyExists"
                and "AlreadyExists" not in str(exc)
            ):
                raise
            _LOGGER.info("%s skipped (already exists): %s", description, exc)
            return

        if self._config_timeout <= 0:
            self._dev_key_waiters.pop(expected_status_opcode, None)
            return

        try:
            status_payload = await asyncio.wait_for(
                waiter, timeout=self._config_timeout
            )
            status_code = status_payload[0] if status_payload else -1
            _LOGGER.info(
                "%s status from local node: 0x%02X (payload=%s)",
                description,
                status_code,
                status_payload.hex(),
            )
        except asyncio.TimeoutError:
            _LOGGER.warning(
                "Timed out waiting for %s status (opcode=0x%X) from local node",
                description,
                expected_status_opcode,
            )
        finally:
            if self._dev_key_waiters.get(expected_status_opcode) is waiter:
                self._dev_key_waiters.pop(expected_status_opcode, None)

    async def _is_bluez_mesh_available(self, bus: MessageBus) -> bool:
        try:
            dbus_intro = await bus.introspect(DBUS_SERVICE, DBUS_PATH)
            dbus_proxy = bus.get_proxy_object(DBUS_SERVICE, DBUS_PATH, dbus_intro)
            dbus_iface = dbus_proxy.get_interface(DBUS_IFACE)
            return bool(await dbus_iface.call_name_has_owner(BLUEZ_MESH_SERVICE))
        except Exception:
            return False

    async def _ensure_meshd_running(self, bus: MessageBus) -> None:
        if await self._is_bluez_mesh_available(bus):
            return

        match = re.match(r"^hci(\d+)$", self.adapter.lower())
        if not match:
            raise RuntimeError(
                f"Cannot start bluetooth-meshd for invalid adapter {self.adapter!r}."
            )
        hci_index = match.group(1)
        if hci_index == "0" and not self._allow_usb_hci0:
            raise RuntimeError("Refusing to start bluetooth-meshd on hci0.")

        # Ensure adapter is down so bluetooth-meshd can claim HCI_CHANNEL_USER cleanly.
        with contextlib.suppress(OSError):
            down_proc = await asyncio.create_subprocess_exec(
                "hciconfig",
                f"hci{hci_index}",
                "down",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await down_proc.wait()

        mesh_storage = self._state_store.data_dir / "bluetooth-mesh"
        mesh_storage.mkdir(parents=True, exist_ok=True)
        meshd_bin = shutil.which("bluetooth-meshd") or "/usr/lib/bluetooth/bluetooth-meshd"
        meshd_args = [
            meshd_bin,
            "--nodetach",
            "--storage",
            str(mesh_storage),
            "--io",
            f"generic:{hci_index}",
        ]
        if logging.getLogger().isEnabledFor(logging.DEBUG):
            meshd_args.append("--debug")
        self._meshd_process = await asyncio.create_subprocess_exec(*meshd_args)

        deadline = asyncio.get_running_loop().time() + 10.0
        while asyncio.get_running_loop().time() < deadline:
            if await self._is_bluez_mesh_available(bus):
                return
            if self._meshd_process.returncode is not None:
                raise RuntimeError(
                    f"bluetooth-meshd exited early with code {self._meshd_process.returncode}"
                )
            await asyncio.sleep(0.2)

        raise RuntimeError("Timed out waiting for org.bluez.mesh on system D-Bus.")

    async def start(self) -> None:
        """Connect to ``org.bluez.mesh`` on the system D-Bus and attach/import node."""
        self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        await self._ensure_meshd_running(self._bus)

        self._bus.export(APP_ROOT_PATH, self._object_manager_iface)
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
            _LOGGER.info("Attaching to existing BlueZ Mesh node (token=0x%016x)", token)
            node_path, _ = await network.call_attach(APP_ROOT_PATH, token)
        else:
            loop = asyncio.get_running_loop()
            self._app_iface.join_future = loop.create_future()
            node_uuid = uuid.UUID(self._config.mesh_uuid).bytes
            dev_key = os.urandom(16)
            net_key = bytes.fromhex(self._config.net_key)
            _LOGGER.info("Importing BlueZ Mesh node (client=0x%04X)", self.client_address)
            await network.call_import(
                APP_ROOT_PATH,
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
            _LOGGER.info("BlueZ Mesh Import complete (token=0x%016x), attaching", token)
            # Allow JoinComplete D-Bus reply to flush before calling Attach.
            await asyncio.sleep(0.2)
            node_path, _ = await network.call_attach(APP_ROOT_PATH, token)

        node_introspection = await self._bus.introspect(BLUEZ_MESH_SERVICE, node_path)
        node_proxy = self._bus.get_proxy_object(
            BLUEZ_MESH_SERVICE, node_path, node_introspection
        )
        self._node_iface = node_proxy.get_interface(BLUEZ_MESH_NODE_IFACE)
        management = node_proxy.get_interface(BLUEZ_MESH_MANAGEMENT_IFACE)
        try:
            await management.call_import_subnet(
                self._config.net_key_index,
                bytes.fromhex(self._config.net_key),
            )
        except DBusError as exc:
            if "AlreadyExists" not in (exc.type or "") and "AlreadyExists" not in str(exc):
                raise
        try:
            await management.call_import_app_key(
                self._config.net_key_index,
                self._config.app_key_index,
                bytes.fromhex(self._config.app_key),
            )
        except DBusError as exc:
            if "AlreadyExists" not in (exc.type or "") and "AlreadyExists" not in str(exc):
                raise

        node_addr, node_dev_key = self._read_local_node_info()
        local_addr = node_addr or self.client_address
        if local_addr != self.client_address:
            _LOGGER.warning(
                "Local BlueZ node.json unicastAddress is 0x%04X (configured client_address=0x%04X); "
                "using 0x%04X for local ConfigAppKeyAdd/ConfigModelAppBind.",
                local_addr,
                self.client_address,
                local_addr,
            )

        if node_dev_key is not None:
            try:
                await management.call_import_remote_node(
                    local_addr, 1, node_dev_key
                )
            except DBusError as exc:
                if (
                    "AlreadyExists" not in (exc.type or "")
                    and "AlreadyExists" not in str(exc)
                ):
                    _LOGGER.warning(
                        "ImportRemoteNode for local node 0x%04X failed: %s",
                        local_addr,
                        exc,
                    )

        app_key_bytes = bytes.fromhex(self._config.app_key)
        key_indexes = bytes(
            [
                self._config.net_key_index & 0xFF,
                ((self._config.net_key_index >> 8) & 0x0F)
                | ((self._config.app_key_index & 0x0F) << 4),
                (self._config.app_key_index >> 4) & 0xFF,
            ]
        )
        app_key_add_payload = _encode_opcode(0x00) + key_indexes + app_key_bytes
        await self._send_local_config_and_wait(
            "ConfigAppKeyAdd",
            lambda: self._node_iface.call_dev_key_send(  # type: ignore[attr-defined]
                self._element_path,
                local_addr,
                True,
                self._config.net_key_index,
                {},
                app_key_add_payload,
            ),
            expected_status_opcode=0x8003,
        )

        bind_payload = _encode_opcode(0x803D) + struct.pack(
            "<HHHH",
            local_addr,
            self._config.app_key_index,
            0x0A8B,
            0x0001,
        )
        await self._send_local_config_and_wait(
            "ConfigModelAppBind",
            lambda: self._node_iface.call_dev_key_send(  # type: ignore[attr-defined]
                self._element_path,
                local_addr,
                True,
                self._config.net_key_index,
                {},
                bind_payload,
            ),
            expected_status_opcode=0x803E,
        )

    async def stop(self) -> None:
        """Disconnect from the system D-Bus and terminate any managed daemon."""
        self._node_iface = None
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None
        if self._meshd_process is not None:
            if self._meshd_process.returncode is None:
                self._meshd_process.terminate()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._meshd_process.wait(), timeout=5.0)
            self._meshd_process = None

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
        await asyncio.to_thread(self._state_store.next_seq_num)
