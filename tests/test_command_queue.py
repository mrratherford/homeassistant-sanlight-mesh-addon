"""Tests for serialized CommandQueue with retries and availability tracking."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from app.command_queue import CommandQueue, LampRuntimeState, MeshTransport
from app.sanlight_protocol import (
    OP_GET_STATUS,
    OP_SET_BRIGHTNESS,
    OP_SET_BRIGHTNESS_STATUS,
    SanlightStatus,
    encode_status_message,
)


class FakeMeshTransport(MeshTransport):
    """In-memory MeshTransport stub for deterministic queue tests."""

    def __init__(self) -> None:
        self._callback: Callable[[int, int, bytes], None] | None = None
        self.sent: list[tuple[int, int, bytes]] = []
        self.in_flight: int = 0
        self.max_in_flight: int = 0
        self.auto_responder: Callable[[int, int, bytes], tuple[int, bytes] | None] | None = None
        self.send_delay: float = 0.0

    def set_message_callback(
        self, cb: Callable[[int, int, bytes], None] | None
    ) -> None:
        self._callback = cb

    def emit_incoming(self, src_address: int, opcode: int, payload: bytes) -> None:
        if self._callback is not None:
            self._callback(src_address, opcode, payload)

    async def send_vendor_message(
        self, dst: int, opcode: int, payload: bytes
    ) -> None:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            self.sent.append((dst, opcode, payload))
            if self.send_delay > 0:
                await asyncio.sleep(self.send_delay)
            if self.auto_responder is not None:
                reply = self.auto_responder(dst, opcode, payload)
                if reply is not None:
                    reply_opcode, reply_payload = reply
                    self.emit_incoming(dst, reply_opcode, reply_payload)
        finally:
            self.in_flight -= 1


@pytest.mark.asyncio
async def test_command_queue_serializes_concurrent_sends() -> None:
    transport = FakeMeshTransport()
    transport.send_delay = 0.02

    def respond(dst: int, opcode: int, payload: bytes) -> tuple[int, bytes] | None:
        if opcode == OP_SET_BRIGHTNESS:
            return encode_status_message(payload[0])
        return None

    transport.auto_responder = respond
    queue = CommandQueue(transport, failure_threshold=3, retry_count=2, ack_timeout=0.2)

    results = await asyncio.gather(
        queue.set_brightness(0x0002, 40),
        queue.set_brightness(0x0003, 70),
        queue.set_brightness(0x0002, 80),
    )

    assert results == [True, True, True]
    assert transport.max_in_flight == 1
    assert len(transport.sent) == 3
    assert queue.get_lamp_state(0x0002).brightness == 80
    assert queue.get_lamp_state(0x0003).brightness == 70


@pytest.mark.asyncio
async def test_command_queue_retries_on_timeout_and_succeeds() -> None:
    transport = FakeMeshTransport()
    attempts = 0

    def respond_on_third_attempt(
        dst: int, opcode: int, payload: bytes
    ) -> tuple[int, bytes] | None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return None
        return encode_status_message(payload[0])

    transport.auto_responder = respond_on_third_attempt
    queue = CommandQueue(
        transport,
        failure_threshold=3,
        retry_count=2,
        ack_timeout=0.03,
        retry_backoff=0.005,
    )

    ok = await queue.set_brightness(0x0002, 65)
    assert ok is True
    assert attempts == 3
    state = queue.get_lamp_state(0x0002)
    assert state.online is True
    assert state.consecutive_failures == 0
    assert state.is_on is True
    assert state.brightness == 65


@pytest.mark.asyncio
async def test_command_queue_marks_offline_only_after_failure_threshold() -> None:
    transport = FakeMeshTransport()
    queue = CommandQueue(
        transport,
        failure_threshold=3,
        retry_count=1,
        ack_timeout=0.02,
        retry_backoff=0.005,
    )

    # Miss 1: still online
    assert await queue.poll_lamp(0x0002) is None
    state = queue.get_lamp_state(0x0002)
    assert state.online is True
    assert state.consecutive_failures == 1

    # Miss 2: still online
    assert await queue.poll_lamp(0x0002) is None
    state = queue.get_lamp_state(0x0002)
    assert state.online is True
    assert state.consecutive_failures == 2

    # Miss 3: reaches threshold -> offline
    assert await queue.poll_lamp(0x0002) is None
    state = queue.get_lamp_state(0x0002)
    assert state.online is False
    assert state.consecutive_failures == 3

    # Passive status arrives -> immediately online again
    status_opcode, status_payload = encode_status_message(55)
    transport.emit_incoming(0x0002, status_opcode, status_payload)
    state = queue.get_lamp_state(0x0002)
    assert state.online is True
    assert state.consecutive_failures == 0
    assert state.is_on is True
    assert state.brightness == 55


@pytest.mark.asyncio
async def test_unplugged_lamp_does_not_block_online_lamp() -> None:
    transport = FakeMeshTransport()

    def respond_only_for_online_lamp(
        dst: int, opcode: int, payload: bytes
    ) -> tuple[int, bytes] | None:
        if dst == 0x0003:
            if opcode == OP_SET_BRIGHTNESS:
                return encode_status_message(payload[0])
            if opcode == OP_GET_STATUS:
                return encode_status_message(70)
        return None

    transport.auto_responder = respond_only_for_online_lamp
    queue = CommandQueue(
        transport,
        failure_threshold=3,
        retry_count=1,
        ack_timeout=0.02,
        retry_backoff=0.005,
    )

    poll_unplugged, set_online = await asyncio.gather(
        queue.poll_lamp(0x0002),
        queue.set_brightness(0x0003, 75),
    )

    assert poll_unplugged is None
    assert set_online is True
    assert queue.get_lamp_state(0x0003) == LampRuntimeState(
        unicast_address=0x0003,
        online=True,
        is_on=True,
        brightness=75,
        consecutive_failures=0,
        last_seen=queue.get_lamp_state(0x0003).last_seen,
    )
    assert queue.get_lamp_state(0x0003).last_seen is not None


@pytest.mark.asyncio
async def test_online_lamp_completes_promptly_while_unplugged_lamp_times_out() -> None:
    transport = FakeMeshTransport()

    def respond_only_for_online_lamp(
        dst: int, opcode: int, payload: bytes
    ) -> tuple[int, bytes] | None:
        if dst == 0x0003 and opcode == OP_SET_BRIGHTNESS:
            return encode_status_message(payload[0])
        return None

    transport.auto_responder = respond_only_for_online_lamp
    # Offline lamp will take 3 * 0.25s + 2 * 0.05s = 0.85s; online lamp should finish in < 0.1s
    queue = CommandQueue(
        transport,
        failure_threshold=3,
        retry_count=2,
        ack_timeout=0.25,
        retry_backoff=0.05,
    )

    loop = asyncio.get_running_loop()
    unplugged_task = asyncio.create_task(queue.poll_lamp(0x0002))
    await asyncio.sleep(0.01)  # ensure unplugged lamp is mid-ack_timeout

    t0 = loop.time()
    online_ok = await queue.set_brightness(0x0003, 60)
    online_elapsed = loop.time() - t0

    assert online_ok is True
    assert online_elapsed < 0.1
    assert await unplugged_task is None


@pytest.mark.asyncio
async def test_transport_exception_retries_and_records_failure() -> None:
    transport = FakeMeshTransport()
    calls = 0

    async def flaky_send(dst: int, opcode: int, payload: bytes) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("D-Bus send failed")

    transport.send_vendor_message = flaky_send  # type: ignore[method-assign]
    queue = CommandQueue(
        transport,
        failure_threshold=2,
        retry_count=2,
        ack_timeout=0.05,
        retry_backoff=0.005,
    )

    # First command: 3 attempts (1 + 2 retries), all raise -> failure #1 (still online)
    assert await queue.set_brightness(0x0002, 50) is False
    assert calls == 3
    assert queue.get_lamp_state(0x0002).consecutive_failures == 1
    assert queue.get_lamp_state(0x0002).online is True

    # Second command: 3 more attempts, all raise -> failure #2 -> offline
    assert await queue.poll_lamp(0x0002) is None
    assert calls == 6
    assert queue.get_lamp_state(0x0002).consecutive_failures == 2
    assert queue.get_lamp_state(0x0002).online is False


@pytest.mark.asyncio
async def test_set_brightness_accepts_set_max_status_ack() -> None:
    transport = FakeMeshTransport()
    observed: list[SanlightStatus] = []

    def handler(dst: int, opcode: int, payload: bytes) -> tuple[int, bytes] | None:
        if opcode == OP_SET_BRIGHTNESS:
            return OP_SET_BRIGHTNESS_STATUS, b""
        return None

    transport.auto_responder = handler
    queue = CommandQueue(transport, on_status=observed.append)

    assert await queue.set_brightness(0x0002, 65) is True
    state = queue.get_lamp_state(0x0002)
    assert state.online is True
    assert state.is_on is True
    assert state.brightness == 65
    assert state.consecutive_failures == 0
    assert state.last_seen is not None
    assert observed == [SanlightStatus(unicast_address=0x0002, is_on=True, brightness=65)]
