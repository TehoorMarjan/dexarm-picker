"""Qt boundary: a single worker owns both the serial port and protocol state."""

from __future__ import annotations

from time import monotonic
from uuid import uuid4

from loguru import logger
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot, Qt, QMetaObject
import serial
from serial.tools import list_ports

from .protocol import ProtocolEngine


class SerialWorker(QObject):
    ports_changed = Signal(object)
    connection_changed = Signal(bool, str)
    connection_health_changed = Signal(str, str)
    exchange = Signal(str, str)
    queue_changed = Signal(object)
    state_changed = Signal(bool, str)
    notice = Signal(str)
    submission_accepted = Signal(str)
    submission_rejected = Signal(str, str)

    def __init__(self, *, ack_timeout: float = 30.0, max_line_bytes: int = 95):
        super().__init__()
        self._port = None
        self._buffer = bytearray()
        self._timer = None
        self._ready_at = 0.0
        self._device = ""
        self._connection_health = "disconnected"
        self._last_received = None
        self.engine = ProtocolEngine(
            self._send, self._changed, self._notice,
            ack_timeout=ack_timeout, max_line_bytes=max_line_bytes,
        )

    @Slot()
    def start(self):
        self._timer = QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    def _changed(self):
        self.queue_changed.emit(self.engine.blocks)
        self.state_changed.emit(self.engine.paused, self.engine.fault or "")

    def _notice(self, message: str):
        if self.engine.fault or message.startswith("Firmware command error:"):
            logger.warning(message)
        else:
            logger.info(message)
        self.notice.emit(message)

    def _set_connection_health(self, state: str, description: str):
        if state != self._connection_health:
            self._connection_health = state
            self.connection_health_changed.emit(state, description)

    @Slot()
    def refresh_ports(self):
        try:
            self.ports_changed.emit([(p.device, p.description) for p in list_ports.comports()])
        except Exception as exc:
            self._notice(f"Could not enumerate serial ports: {exc}")

    @Slot(str, int)
    def connect_device(self, device: str, baudrate: int):
        self.disconnect_device()
        self._device = device
        try:
            # POSIX exclusive access avoids another host stealing acknowledgments.
            import os
            options = {"exclusive": True} if os.name == "posix" else {}
            self._port = serial.Serial(device, baudrate, timeout=0, write_timeout=0.5, **options)
            self._buffer.clear()
            self._set_connection_health("waiting", f"Waiting for reply from {device}")
            # Opening USB serial can reset firmware. Drain and display startup traffic
            # before enabling submissions; do not flush away any exchange evidence.
            self._ready_at = monotonic() + 2.0
            self.connection_changed.emit(False, f"Opening {device} — waiting for startup…")
            logger.info("Serial port opened: {} at {} baud", device, baudrate)
        except (OSError, ValueError, serial.SerialException) as exc:
            self._port = None
            self.connection_changed.emit(False, "Disconnected")
            self._notice(f"Could not open {device}: {exc}")

    @Slot()
    def disconnect_device(self):
        port, self._port = self._port, None
        self._ready_at = 0.0
        self._last_received = None
        if self._buffer:
            self.exchange.emit("RX", self._buffer.decode("ascii", errors="backslashreplace"))
            self._buffer.clear()
        self.engine.disconnect()
        if port is not None:
            try:
                port.close()
            except (OSError, serial.SerialException) as exc:
                logger.warning("Closing serial port: {}", exc)
            logger.info("Serial port closed: {}", self._device)
        self.connection_changed.emit(False, "Disconnected")
        self._set_connection_health("disconnected", "Disconnected")

    def _send(self, payload: bytes):
        if self._port is None:
            raise OSError("Serial port is closed")
        written = self._port.write(payload)
        if written:
            self.exchange.emit("TX", payload[:written].decode("ascii"))
        if written != len(payload):
            raise OSError(f"Partial serial write ({written}/{len(payload)} bytes); reconnect required")

    @Slot()
    def _poll(self):
        if self._port is None:
            return
        try:
            # Bound work per tick so a noisy device cannot starve cancellation slots.
            payload = self._port.read(min(self._port.in_waiting, 65536))
            if payload:
                self._last_received = monotonic()
                self._set_connection_health("connected", f"Receiving data from {self._device}")
            elif self._last_received is not None and monotonic() - self._last_received > 2.0:
                self._set_connection_health(
                    "waiting", f"No data from {self._device} for over 2 seconds"
                )
            self._buffer.extend(payload)
            while b"\n" in self._buffer:
                end = self._buffer.index(b"\n") + 1
                raw = bytes(self._buffer[:end])
                del self._buffer[:end]
                line = raw.decode("ascii", errors="backslashreplace")
                self.exchange.emit("RX", line)
                if self.engine.connected:
                    self.engine.receive(line.rstrip("\r\n"))
            if len(self._buffer) > 65536:
                self.exchange.emit("RX", self._buffer.decode("ascii", errors="backslashreplace"))
                self._buffer.clear()
                raise OSError("Received more than 64 KiB without a line ending")
            if self._ready_at and monotonic() >= self._ready_at:
                # Don't accept a partial startup acknowledgment as a later reply.
                if self._buffer:
                    self._ready_at = monotonic() + 0.1
                else:
                    self._ready_at = 0.0
                    self.engine.connect()
                    self.connection_changed.emit(True, f"Serial port open: {self._device}")
            self.engine.tick()
        except (OSError, serial.SerialException) as exc:
            self._notice(f"Serial connection lost: {exc}")
            self.disconnect_device()

    @Slot(str, str, str)
    def submit(self, text: str, label: str, request_id: str = ""):
        try:
            self.engine.submit(text, label)
        except ValueError as exc:
            self.submission_rejected.emit(request_id, str(exc))
            self._notice(str(exc))
        else:
            self.submission_accepted.emit(request_id)

    @Slot(str)
    def cancel(self, block_id: str):
        self.engine.cancel(block_id)

    @Slot()
    def pause(self):
        self.engine.pause()

    @Slot()
    def resume(self):
        self.engine.resume()

    @Slot()
    def stop(self):
        if self._timer is not None:
            self._timer.stop()
        self.disconnect_device()


class Controller(QObject):
    """GUI-thread facade. Commands cross the thread boundary only through signals."""

    ports_changed = Signal(object)
    connection_changed = Signal(bool, str)
    connection_health_changed = Signal(str, str)
    exchange = Signal(str, str)
    queue_changed = Signal(object)
    state_changed = Signal(bool, str)
    notice = Signal(str)
    submission_accepted = Signal(str)
    submission_rejected = Signal(str, str)
    _refresh = Signal()
    _connect = Signal(str, int)
    _disconnect = Signal()
    _submit = Signal(str, str, str)
    _cancel = Signal(str)
    _pause = Signal()
    _resume = Signal()

    def __init__(self, *, ack_timeout: float = 30.0, max_line_bytes: int = 95):
        super().__init__()
        self.connected = False
        self.connection_health = "disconnected"
        self._closed = False
        self._thread = QThread(self)
        self._thread.setObjectName("DexArm serial")
        self._worker = SerialWorker(ack_timeout=ack_timeout, max_line_bytes=max_line_bytes)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.start)
        self._thread.finished.connect(self._worker.deleteLater)
        for name in ("ports_changed", "exchange", "queue_changed", "state_changed", "notice",
                     "submission_accepted", "submission_rejected"):
            getattr(self._worker, name).connect(getattr(self, name))
        self._worker.connection_changed.connect(self._on_connection)
        self._worker.connection_health_changed.connect(self._on_connection_health)
        for signal_name, method in (
            ("_refresh", "refresh_ports"), ("_connect", "connect_device"),
            ("_disconnect", "disconnect_device"), ("_submit", "submit"),
            ("_cancel", "cancel"), ("_pause", "pause"), ("_resume", "resume"),
        ):
            getattr(self, signal_name).connect(getattr(self._worker, method))
        self._thread.start()

    @Slot(bool, str)
    def _on_connection(self, connected: bool, description: str):
        self.connected = connected
        self.connection_changed.emit(connected, description)

    @Slot(str, str)
    def _on_connection_health(self, state: str, description: str):
        self.connection_health = state
        self.connection_health_changed.emit(state, description)

    def refresh_ports(self):
        self._refresh.emit()

    def connect_device(self, device: str, baudrate: int):
        self._connect.emit(device, baudrate)

    def disconnect_device(self):
        self._disconnect.emit()

    def submit(self, text: str, label: str) -> str:
        request_id = uuid4().hex
        self._submit.emit(text, label, request_id)
        return request_id

    def cancel(self, block_id: str):
        self._cancel.emit(block_id)

    def pause(self):
        self._pause.emit()

    def resume(self):
        self._resume.emit()

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        QMetaObject.invokeMethod(self._worker, "stop", Qt.ConnectionType.BlockingQueuedConnection)
        self._thread.quit()
        self._thread.wait()
