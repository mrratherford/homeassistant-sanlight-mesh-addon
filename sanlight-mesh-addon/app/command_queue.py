"""Serialized Bluetooth Mesh command queue with retries and availability tracking."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import time
from typing import Protocol, runtime_checkable

from app.sanlight_protocol import (
    SanlightStatus,
    decode_status_message,
    encode_get_status,
    encode_set_brightness,
    is_set_brightness_ack,
)

_LOGGER = logging.getLogger(__name__)


@runtime_checkable
class MeshTransport(Protocol):
    """Abstract Bluetooth Mesh vendor message transport."""

    async def send_vendor_message(
        self, dst: int, opcode: int, payload: bytes
    ) -> None:
        """Send a vendor model message to ``dst``."""

    def set_message_callback(
        self, cb: Callable[[int, int, bytes], None] | None
    ) -> None:
        """Register callback ``(src_address, opcode, payload)`` for incoming messages."""


@dataclass
class LampRuntimeState:
    """In-memory runtime state and availability for a single lamp."""

    unicast_address: int
    online: bool = True
    is_on: bool = False
    brightness: int = 0
    consecutive_failures: int = 0
    last_seen: float | None = None


class CommandQueue:
    """Serialized per-network command queue with bounded retries and availability tracking."""

    def __init__(
        self,
        transport: MeshTransport,
        failure_threshold: int = 3,
        retry_count: int = 2,
        ack_timeout: float = 1.5,
        retry_backoff: float = 0.05,
        on_status: Callable[[SanlightStatus], None] | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1.")
        if retry_count < 0:
            raise ValueError("retry_count must be >= 0.")
        if ack_timeout <= 0:
            raise ValueError("ack_timeout must be > 0.")

        self._transport = transport
        self._failure_threshold = failure_threshold
        self._retry_count = retry_count
        self._ack_timeout = ack_timeout
        self._retry_backoff = retry_backoff
        self._on_status = on_status

        self._lock = asyncio.Lock()
        self._addr_locks: dict[int, asyncio.Lock] = {}
        self._states: dict[int, LampRuntimeState] = {}
        self._waiters: dict[int, asyncio.Future[SanlightStatus | None]] = {}

        self._transport.set_message_callback(self._handle_incoming_message)

    def get_lamp_state(self, addr: int) -> LampRuntimeState:
        """Return the current runtime state for ``addr``, creating a default if unseen."""
        state = self._states.get(addr)
        if state is None:
            state = LampRuntimeState(unicast_address=addr)
            self._states[addr] = state
        return state

    def _apply_status(self, status: SanlightStatus) -> None:
        state = self.get_lamp_state(status.unicast_address)
        state.online = True
        state.is_on = status.is_on
        state.brightness = status.brightness
        state.consecutive_failures = 0
        state.last_seen = time.monotonic()

    def _record_failure(self, addr: int) -> None:
        state = self.get_lamp_state(addr)
        state.consecutive_failures += 1
        if state.consecutive_failures >= self._failure_threshold:
            state.online = False

    def _handle_incoming_message(
        self, src_address: int, opcode: int, payload: bytes
    ) -> None:
        if is_set_brightness_ack(src_address, opcode):
            state = self.get_lamp_state(src_address)
            state.online = True
            state.consecutive_failures = 0
            state.last_seen = time.monotonic()
            waiter = self._waiters.get(src_address)
            if waiter is not None and not waiter.done():
                waiter.set_result(None)
            return

        status = decode_status_message(src_address, opcode, payload)
        if status is None:
            return

        self._apply_status(status)

        waiter = self._waiters.get(status.unicast_address)
        if waiter is not None and not waiter.done():
            waiter.set_result(status)

        if self._on_status is not None:
            self._on_status(status)

    async def _send_and_wait(
        self, addr: int, opcode: int, payload: bytes
    ) -> tuple[bool, SanlightStatus | None]:
        loop = asyncio.get_running_loop()
        attempts = 1 + self._retry_count
        addr_lock = self._addr_locks.setdefault(addr, asyncio.Lock())

        async with addr_lock:
            for attempt in range(attempts):
                waiter: asyncio.Future[SanlightStatus | None] = loop.create_future()
                try:
                    async with self._lock:
                        self._waiters[addr] = waiter
                        await self._transport.send_vendor_message(addr, opcode, payload)
                    status = await asyncio.wait_for(waiter, timeout=self._ack_timeout)
                    return True, status
                except asyncio.TimeoutError:
                    _LOGGER.debug(
                        "Mesh ack timeout for 0x%04X (opcode=0x%X, attempt %d/%d)",
                        addr,
                        opcode,
                        attempt + 1,
                        attempts,
                    )
                except Exception as exc:
                    _LOGGER.warning(
                        "Mesh send/wait failed for 0x%04X (opcode=0x%X, attempt %d/%d): %s",
                        addr,
                        opcode,
                        attempt + 1,
                        attempts,
                        exc,
                    )
                finally:
                    if self._waiters.get(addr) is waiter:
                        self._waiters.pop(addr, None)

                if attempt + 1 < attempts and self._retry_backoff > 0:
                    await asyncio.sleep(self._retry_backoff)

            self._record_failure(addr)
            return False, None

    async def set_brightness(self, addr: int, pct: int) -> bool:
        """Set lamp brightness at ``addr`` with serialized retries.

        Returns ``True`` if an acknowledgment (0xC70A8B) or status (0xC90A8B)
        was received, ``False`` otherwise.
        """
        opcode, payload = encode_set_brightness(pct)
        acked, status = await self._send_and_wait(addr, opcode, payload)
        if acked and status is None:
            normalized = payload[0]
            self._apply_status(
                SanlightStatus(
                    unicast_address=addr,
                    is_on=normalized > 0,
                    brightness=normalized,
                )
            )
            if self._on_status is not None:
                self._on_status(
                    SanlightStatus(
                        unicast_address=addr,
                        is_on=normalized > 0,
                        brightness=normalized,
                    )
                )
        return acked

    async def poll_lamp(self, addr: int) -> SanlightStatus | None:
        """Query lamp status at ``addr`` with serialized retries.

        Returns ``SanlightStatus`` on success, or ``None`` if all attempts timed out.
        """
        opcode, payload = encode_get_status()
        _acked, status = await self._send_and_wait(addr, opcode, payload)
        return status
