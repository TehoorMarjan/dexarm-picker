"""Conservative, transport-independent queue for a Marlin G-code connection.

An ``ok`` acknowledges receipt/processing by the firmware; it does not prove
that a movement has physically finished. All calls belong on one worker thread.
"""

from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass
from time import monotonic
from typing import Callable
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class QueueBlock:
    """Immutable view of a submitted batch; remaining excludes cancelled lines."""

    id: str
    label: str
    total: int
    completed: int
    remaining: int
    status: str
    errors: int = 0


@dataclass(slots=True)
class _Batch:
    id: str
    label: str
    total: int
    pending: deque[bytes]
    completed: int = 0
    cancelled: bool = False
    uncertain: bool = False
    errors: int = 0


@dataclass(slots=True)
class _InFlight:
    batch: _Batch
    deadline: float
    reported_error: bool = False


_ACK = re.compile(r"^ok(?:\s|$)", re.IGNORECASE)
_BUSY = re.compile(r"^(?:echo:\s*)?busy(?:\s|:|$)", re.IGNORECASE)
# Marlin sometimes prefixes a fatal diagnostic with Error:, echo:, or both.
# Match specific fatal/stream-invalidating messages, never arbitrary mentions of
# these words later in a command diagnostic.
_MESSAGE_PREFIX = re.compile(r"^(?:(?:echo|error)\s*:\s*)+", re.IGNORECASE)
_FAULT = re.compile(
    r"^(?:resend\b|rs\b|!!|printer\s+halted\b|kill\s*\(\s*\)\s+called\b|killed\b|"
    r"checksum\s+mismatch\b|no\s+checksum\s+with\s+line\s+number\b|"
    r"no\s+line\s+number\s+with\s+checksum\b|"
    r"line\s+number\s+is\s+not\s+last\s+line\s+number\s*\+\s*1\b|"
    r"line\s+(?:number|sequence)\s+(?:mismatch\b|out\s+of\s+(?:sequence|order)\b)|"
    r"start\b|marlin(?:\s|$)|powerup\b|brown\s*out\b|external\s+reset\b|"
    r"watchdog\s+reset\b|software\s+reset\b)",
    re.IGNORECASE,
)
_COMMAND_ERROR = re.compile(
    r"^(?:echo\s*:\s*)*(?:error\b|unknown\s+command\b|printer\s+stopped\b)",
    re.IGNORECASE,
)
_NUMBERED = re.compile(r"^N[+-]?\d", re.IGNORECASE)


class ProtocolEngine:
    """Send one unnumbered ASCII line at a time and wait for its exact ACK.

    A protocol fault latches until a disconnect/reconnect cycle. Command error
    diagnostics are recorded while waiting for the original ACK. Never retry a
    command automatically: a missing ACK cannot establish whether it ran.
    """

    def __init__(
        self,
        send: Callable[[bytes], None],
        on_change: Callable[[], None],
        on_notice: Callable[[str], None],
        *,
        ack_timeout: float = 30.0,
        max_line_bytes: int = 95,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not math.isfinite(ack_timeout) or ack_timeout <= 0:
            raise ValueError("Acknowledgement timeout must be a positive finite number.")
        if isinstance(max_line_bytes, bool) or not isinstance(max_line_bytes, int) or max_line_bytes < 1:
            raise ValueError("Maximum line length must be a positive integer.")
        self._send = send
        self._on_change = on_change
        self._on_notice = on_notice
        self._ack_timeout = ack_timeout
        self._max_line_bytes = max_line_bytes
        self._clock = clock
        self._batches: list[_Batch] = []
        self._inflight: _InFlight | None = None
        self._connected = False
        self._paused = False
        self._fault: str | None = None
        self._dispatching = False

    @property
    def blocks(self) -> tuple[QueueBlock, ...]:
        return tuple(self._snapshot(batch) for batch in self._batches)

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def fault(self) -> str | None:
        return self._fault

    def connect(self) -> None:
        """Start a fresh transport session after the caller has opened it."""
        if self._connected:
            return  # In particular, do not allow this to clear a latched fault.
        self._connected = True
        self._paused = False
        self._fault = None
        self._inflight = None
        self._changed()

    def disconnect(self, reason: str = "Disconnected") -> None:
        inflight = self._inflight
        if inflight is not None:
            inflight.batch.uncertain = True
        self._inflight = None
        for batch in self._batches:
            if batch.pending:
                batch.pending.clear()
                batch.cancelled = True
        self._connected = False
        self._paused = False
        if inflight is not None:
            self._on_notice(
                f"{reason}. The in-flight command may have executed; its result is uncertain. "
                "Unsent commands were cancelled."
            )
        self._changed()

    def submit(self, text: str, label: str) -> str:
        if not self._connected:
            raise ValueError("Connect to the robot before submitting commands.")
        if self._fault:
            raise ValueError("Protocol fault: disconnect and reconnect before submitting commands.")
        lines = self._prepare(text)
        batch = _Batch(uuid4().hex, label.strip() or "Commands", len(lines), deque(lines))
        self._batches.append(batch)
        self._changed()
        self._dispatch()
        return batch.id

    def cancel(self, block_id: str) -> None:
        batch = next((item for item in self._batches if item.id == block_id), None)
        if batch is None or not batch.pending:
            return
        count = len(batch.pending)
        batch.pending.clear()
        batch.cancelled = True
        self._on_notice(f"Cancelled {count} unsent command(s) in {batch.label}.")
        self._changed()
        self._dispatch()

    def pause(self) -> None:
        self._paused = True
        self._changed()

    def resume(self) -> None:
        self._paused = False
        self._changed()
        self._dispatch()

    def receive(self, line: str) -> None:
        """Consume one decoded serial line; stale/disconnected input is ignored."""
        if not self._connected or self._fault:
            return
        self.tick()
        if self._fault:
            return
        message = line.strip()
        if _FAULT.match(_MESSAGE_PREFIX.sub("", message)):
            self._fail(f"Firmware halted the queue: {message}")
            return
        inflight = self._inflight
        if _COMMAND_ERROR.match(message):
            if inflight is not None and not inflight.reported_error:
                inflight.reported_error = True
                inflight.batch.errors += 1
                self._changed()
            self._on_notice(f"Firmware command error: {message}")
            return
        if inflight is None:
            return
        if _ACK.match(message):
            inflight.batch.completed += 1
            self._inflight = None
            self._changed()
            self._dispatch()
        elif _BUSY.match(message):
            inflight.deadline = self._clock() + self._ack_timeout

    def tick(self) -> None:
        if (self._connected and not self._fault and self._inflight is not None
                and self._clock() >= self._inflight.deadline):
            self._fail("Acknowledgement timeout; the in-flight command's result is uncertain.")

    def _prepare(self, text: str) -> list[bytes]:
        try:
            text.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("G-code must contain ASCII characters only.") from exc
        if any((ord(char) < 32 and char not in "\r\n") or ord(char) == 127 for char in text):
            raise ValueError("G-code contains an unsupported control character.")
        lines: list[bytes] = []
        for number, raw in enumerate(text.splitlines(), 1):
            command = raw.partition(";")[0].strip()
            if not command:
                continue
            if _NUMBERED.match(command) or "*" in command:
                raise ValueError(f"Line {number}: numbered/checksummed G-code is unsupported.")
            encoded = command.encode("ascii")
            if len(encoded) > self._max_line_bytes:
                raise ValueError(f"Line {number} exceeds the {self._max_line_bytes}-byte limit.")
            lines.append(encoded + b"\n")
        if not lines:
            raise ValueError("No G-code commands were provided.")
        return lines

    def _snapshot(self, batch: _Batch) -> QueueBlock:
        active = self._inflight is not None and self._inflight.batch is batch
        if batch.uncertain:
            status = "uncertain"
        elif active:
            status = "running"
        elif batch.pending:
            status = "blocked" if self._fault else "paused" if self._paused else "queued"
        elif batch.cancelled:
            status = "cancelled"
        else:
            status = "completed_with_errors" if batch.errors else "completed"
        return QueueBlock(batch.id, batch.label, batch.total, batch.completed,
                          len(batch.pending) + int(active), status, batch.errors)

    def _dispatch(self) -> None:
        if self._dispatching:
            return
        self._dispatching = True
        try:
            while self._connected and not self._paused and not self._fault and self._inflight is None:
                batch = next((item for item in self._batches if item.pending), None)
                if batch is None:
                    return
                payload = batch.pending.popleft()
                self._inflight = _InFlight(batch, self._clock() + self._ack_timeout)
                try:
                    self._send(payload)
                except Exception as exc:
                    self._fail(f"Serial write failed; command delivery is uncertain: {exc}")
                    return
                self._changed()
        finally:
            self._dispatching = False

    def _fail(self, message: str) -> None:
        self._fault = message
        uncertainty = ""
        if self._inflight is not None:
            self._inflight.batch.uncertain = True
            uncertainty = " The in-flight command may have executed; its result is uncertain."
        self._on_notice(message + uncertainty + " Dispatch stopped. Disconnect and reconnect to recover; "
                        "commands will not be retried automatically.")
        self._changed()

    def _changed(self) -> None:
        # Bound terminal history without limiting the number/length of live batches.
        terminal = [item for item in self._batches
                    if not item.pending and (self._inflight is None or self._inflight.batch is not item)]
        remove = {item.id for item in terminal[:-200]}
        if remove:
            self._batches = [item for item in self._batches if item.id not in remove]
        self._on_change()
