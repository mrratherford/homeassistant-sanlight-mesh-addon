"""Service entrypoint, Supervisor MQTT discovery, and runtime lifecycle."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
import contextlib
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import signal
from typing import Any

import aiohttp
from aiohttp import web
import paho.mqtt.client as mqtt

from app.command_queue import CommandQueue
from app.config import PersistentStateStore
from app.mesh_cdb import MeshConfig, parse_sanlight_mesh_json
from app.mesh_diff import MeshDiff
from app.mesh_transport import (
    BluezMeshTransport,
    HciAdapterInfo,
    list_all_bluetooth_adapters,
    list_dedicated_usb_adapters,
    validate_usb_adapter,
)
from app.mqtt_bridge import MqttBridge
from app.sanlight_protocol import SanlightStatus
from app.web_ui import PendingSetup, StagedReimport, create_web_app

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class AddonOptions:
    """Home Assistant add-on configuration options."""

    poll_interval_seconds: int = 45
    failure_threshold: int = 3
    default_turn_on_brightness: int = 50
    log_level: str = "info"


@dataclass(frozen=True)
class MqttSettings:
    """MQTT broker connection parameters."""

    host: str = "core-mosquitto"
    port: int = 1883
    username: str | None = None
    password: str | None = None


def load_addon_options(data_dir: Path) -> AddonOptions:
    """Load add-on options from ``/data/options.json`` with safe defaults."""
    options_path = data_dir / "options.json"
    if not options_path.is_file():
        return AddonOptions()
    try:
        raw = json.loads(options_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _LOGGER.warning("Failed to read %s: %s; using defaults.", options_path, exc)
        return AddonOptions()

    return AddonOptions(
        poll_interval_seconds=max(10, int(raw.get("poll_interval_seconds", 45))),
        failure_threshold=max(1, int(raw.get("failure_threshold", 3))),
        default_turn_on_brightness=max(
            20, min(100, int(raw.get("default_turn_on_brightness", 50)))
        ),
        log_level=str(raw.get("log_level", "info")).lower(),
    )


async def discover_mqtt_settings() -> MqttSettings:
    """Discover MQTT credentials via Supervisor API, falling back to env vars."""
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN", "").strip()
    if supervisor_token:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    "http://supervisor/services/mqtt",
                    headers={"Authorization": f"Bearer {supervisor_token}"},
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as resp:
                    if resp.status == 200:
                        payload = await resp.json()
                        data = payload.get("data") or {}
                        host = str(data.get("host") or "").strip()
                        if host:
                            return MqttSettings(
                                host=host,
                                port=int(data.get("port") or 1883),
                                username=data.get("username") or None,
                                password=data.get("password") or None,
                            )
                    else:
                        _LOGGER.warning(
                            "Supervisor MQTT discovery returned HTTP %s; using env fallback.",
                            resp.status,
                        )
        except Exception as exc:
            _LOGGER.warning(
                "Supervisor MQTT discovery failed (%s); using env fallback.", exc
            )

    return MqttSettings(
        host=os.environ.get("MQTT_HOST", "core-mosquitto"),
        port=int(os.environ.get("MQTT_PORT", "1883")),
        username=os.environ.get("MQTT_USERNAME") or None,
        password=os.environ.get("MQTT_PASSWORD") or None,
    )


class PahoMqttClient:
    """Asyncio-friendly ``paho-mqtt`` client wrapper."""

    def __init__(
        self,
        settings: MqttSettings,
        loop: asyncio.AbstractEventLoop,
        on_command: Callable[[str, str], Coroutine[Any, Any, None]],
    ) -> None:
        self._settings = settings
        self._loop = loop
        self._on_command = on_command
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="sanlight-mesh-addon",
        )
        if settings.username:
            self._client.username_pw_set(settings.username, settings.password)
        self._client.on_connect = self._handle_connect
        self._client.on_message = self._handle_message

    def _handle_connect(
        self,
        client: mqtt.Client,
        _userdata: Any,
        _flags: Any,
        reason_code: Any,
        _properties: Any = None,
    ) -> None:
        if reason_code == 0:
            _LOGGER.info(
                "Connected to MQTT broker %s:%s",
                self._settings.host,
                self._settings.port,
            )
            client.subscribe("sanlight/light/+/set")
            client.subscribe("sanlight/group/+/set")
        else:
            _LOGGER.warning("MQTT connection failed with reason: %s", reason_code)

    def _handle_message(
        self, _client: mqtt.Client, _userdata: Any, msg: mqtt.MQTTMessage
    ) -> None:
        try:
            payload = msg.payload.decode("utf-8")
        except UnicodeDecodeError:
            return
        asyncio.run_coroutine_threadsafe(
            self._on_command(msg.topic, payload),
            self._loop,
        )

    def start(self) -> None:
        """Connect to the MQTT broker and start the network loop."""
        self._client.connect_async(self._settings.host, self._settings.port, keepalive=60)
        self._client.loop_start()

    def stop(self) -> None:
        """Stop the network loop and disconnect cleanly."""
        self._client.loop_stop()
        with contextlib.suppress(Exception):
            self._client.disconnect()

    def publish(self, topic: str, payload: str, retain: bool = False) -> Any:
        """Publish an MQTT message."""
        return self._client.publish(topic, payload, retain=retain)


class AddonRuntime:
    """Coordinates Mesh transport, CommandQueue, MQTT bridge, polling, and Web UI."""

    def __init__(
        self,
        data_dir: Path | str,
        options: AddonOptions | None = None,
        ingress_port: int = 8099,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.options = options or load_addon_options(self.data_dir)
        self.ingress_port = ingress_port
        self.state_store = PersistentStateStore(self.data_dir)

        self.mesh_config: MeshConfig | None = None
        self.transport: BluezMeshTransport | None = None
        self.command_queue: CommandQueue | None = None
        self.mqtt_client: PahoMqttClient | None = None
        self.mqtt_bridge: MqttBridge | None = None

        self.staged_reimport: StagedReimport | None = None
        self.pending_setup: PendingSetup | None = None

        self._poll_task: asyncio.Task[None] | None = None
        self._web_runner: web.AppRunner | None = None

    def list_adapters(self) -> list[HciAdapterInfo]:
        """Return available dedicated USB Bluetooth adapters."""
        return list_dedicated_usb_adapters()

    def list_all_adapters(self) -> list[HciAdapterInfo]:
        """Return all local Bluetooth adapters (USB and onboard)."""
        return list_all_bluetooth_adapters()

    def _on_mesh_status(self, status: SanlightStatus) -> None:
        if self.mqtt_bridge is not None:
            self.mqtt_bridge.publish_lamp_state(
                status.unicast_address,
                is_on=status.is_on,
                brightness=status.brightness,
                available=True,
            )

    async def _handle_mqtt_command(self, topic: str, payload: str) -> None:
        if self.mqtt_bridge is not None:
            await self.mqtt_bridge.handle_command_message(topic, payload)

    async def _start_mesh_pipeline(
        self,
        adapter: str,
        mesh_config: MeshConfig,
        client_address: int,
        *,
        publish_discovery: bool = True,
    ) -> None:
        await self._stop_mesh_pipeline()

        all_adapters = self.list_all_adapters()
        validated_adapter = validate_usb_adapter(
            adapter, all_adapters, allow_onboard=True
        )
        allow_any_hci0 = any(
            a.name.lower() == validated_adapter.lower() for a in all_adapters
        )
        setattr(self.state_store, "_allow_usb_hci0", allow_any_hci0)

        transport = BluezMeshTransport(
            adapter=validated_adapter,
            config=mesh_config,
            client_address=client_address,
            state_store=self.state_store,
            allow_usb_hci0=allow_any_hci0,
        )
        try:
            await transport.start()
        except Exception:
            await transport.stop()
            raise

        command_queue = CommandQueue(
            transport=transport,
            failure_threshold=self.options.failure_threshold,
            on_status=self._on_mesh_status,
        )
        assert self.mqtt_client is not None
        mqtt_bridge = MqttBridge(
            mqtt_client=self.mqtt_client,
            command_queue=command_queue,
            state_store=self.state_store,
            default_turn_on_brightness=self.options.default_turn_on_brightness,
        )
        if publish_discovery:
            mqtt_bridge.publish_discovery(mesh_config)
        else:
            mqtt_bridge.register_config(mesh_config)

        self.transport = transport
        self.command_queue = command_queue
        self.mqtt_bridge = mqtt_bridge
        self.mesh_config = mesh_config
        self._poll_task = asyncio.create_task(self._polling_loop())

    async def _stop_mesh_pipeline(self) -> None:
        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None

        if self.transport is not None:
            await self.transport.stop()
            self.transport = None

        self.command_queue = None
        self.mqtt_bridge = None

    async def _polling_loop(self) -> None:
        while True:
            try:
                config = self.mesh_config
                queue = self.command_queue
                bridge = self.mqtt_bridge
                if config is not None and queue is not None and bridge is not None:
                    for lamp in config.lamps:
                        status = await queue.poll_lamp(lamp.unicast_address)
                        if status is None:
                            runtime = queue.get_lamp_state(lamp.unicast_address)
                            if runtime.last_seen is not None:
                                bridge.publish_lamp_state(
                                    lamp.unicast_address,
                                    is_on=runtime.is_on,
                                    brightness=runtime.brightness,
                                    available=runtime.online,
                                )
                            elif not runtime.online:
                                bridge.publish_lamp_availability(
                                    lamp.unicast_address,
                                    available=False,
                                )
            except Exception:
                _LOGGER.exception("Unhandled error during polling cycle")
            await asyncio.sleep(self.options.poll_interval_seconds)

    async def apply_setup(
        self,
        adapter: str,
        mesh_json_raw: str,
        mesh_config: MeshConfig,
        client_address: int,
    ) -> None:
        """Start mesh/MQTT runtime and persist configuration only on success."""
        previous_adapter = (
            self.transport.adapter
            if self.transport is not None
            else self.state_store.load().adapter
        )
        if previous_adapter and previous_adapter.lower() != adapter.lower():
            _LOGGER.info(
                "Switching Bluetooth adapter from %s to %s; restarting bluetooth-meshd",
                previous_adapter,
                adapter,
            )
            await self._stop_mesh_pipeline()
            with contextlib.suppress(OSError):
                proc = await asyncio.create_subprocess_exec(
                    "pkill",
                    "-TERM",
                    "-x",
                    "bluetooth-meshd",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await proc.wait()
                await asyncio.sleep(0.5)

        await self._start_mesh_pipeline(adapter, mesh_config, client_address)
        all_adapters = self.list_all_adapters()
        allow_any_hci0 = any(
            a.name.lower() == adapter.lower() for a in all_adapters
        )
        state = self.state_store.load()
        state.adapter = adapter
        state.mesh_json_raw = mesh_json_raw
        state.client_unicast_address = client_address
        self.state_store.save(state, allow_usb_hci0=allow_any_hci0)

    async def apply_reimport(
        self,
        diff: MeshDiff,
        new_config: MeshConfig,
        new_raw: str,
    ) -> None:
        """Apply confirmed mesh re-import diff and persist."""
        if self.mqtt_bridge is not None:
            self.mqtt_bridge.apply_diff(diff, new_config)

        state = self.state_store.load()
        state.mesh_json_raw = new_raw
        self.state_store.save(state)
        self.mesh_config = new_config

        if not diff.same_mesh:
            token_path = self.data_dir / "bluez_mesh_token"
            if token_path.exists():
                token_path.unlink()
            if state.adapter and state.client_unicast_address:
                await self._start_mesh_pipeline(
                    state.adapter,
                    new_config,
                    state.client_unicast_address,
                    publish_discovery=False,
                )

    async def start(self) -> None:
        """Start MQTT client, Web UI server, and (if configured) mesh pipeline."""
        loop = asyncio.get_running_loop()
        mqtt_settings = await discover_mqtt_settings()
        self.mqtt_client = PahoMqttClient(
            settings=mqtt_settings,
            loop=loop,
            on_command=self._handle_mqtt_command,
        )
        self.mqtt_client.start()

        web_app = create_web_app(self)
        self._web_runner = web.AppRunner(web_app)
        await self._web_runner.setup()
        site = web.TCPSite(self._web_runner, "0.0.0.0", self.ingress_port)
        await site.start()
        _LOGGER.info("Ingress Web UI listening on 0.0.0.0:%d", self.ingress_port)

        state = self.state_store.load()
        if (
            state.adapter is not None
            and state.client_unicast_address is not None
            and state.mesh_json_raw is not None
        ):
            try:
                mesh_config = parse_sanlight_mesh_json(state.mesh_json_raw)
                await self._start_mesh_pipeline(
                    state.adapter, mesh_config, state.client_unicast_address
                )
            except Exception as exc:
                _LOGGER.error(
                    "Failed to start mesh pipeline from saved state: %s", exc
                )

    async def stop(self) -> None:
        """Gracefully shut down polling, BlueZ Mesh transport, MQTT, and Web UI."""
        await self._stop_mesh_pipeline()
        if self.mqtt_client is not None:
            self.mqtt_client.stop()
            self.mqtt_client = None
        if self._web_runner is not None:
            await self._web_runner.cleanup()
            self._web_runner = None


async def _run_service() -> None:
    data_dir = Path(os.environ.get("SANLIGHT_DATA_DIR", "/data"))
    options = load_addon_options(data_dir)
    logging.basicConfig(
        level=getattr(logging, options.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    ingress_port = int(os.environ.get("INGRESS_PORT", "8099"))
    runtime = AddonRuntime(
        data_dir=data_dir,
        options=options,
        ingress_port=ingress_port,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    await runtime.start()
    try:
        await stop_event.wait()
    finally:
        await runtime.stop()


def main() -> None:
    """CLI entrypoint for ``python3 -m app.main``."""
    asyncio.run(_run_service())


if __name__ == "__main__":
    main()
