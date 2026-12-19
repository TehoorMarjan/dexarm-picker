"""Exercise the Qt/serial boundary using a real pseudo-terminal, never an arm."""

import os
import sys
from time import monotonic

import pytest

from dexarm_pick_sort.controller import Controller, SerialWorker


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux pseudo-terminal integration")


@pytest.fixture
def terminal():
    import pty

    master, slave = pty.openpty()
    os.set_blocking(master, False)
    yield master, os.ttyname(slave)
    os.close(master)
    os.close(slave)


def read_available(fd):
    try:
        return os.read(fd, 65536)
    except BlockingIOError:
        return b""


def test_worker_serial_exchange_and_individual_cancellation(qtbot, terminal):
    master, device = terminal
    worker = SerialWorker()
    trace = []
    worker.exchange.connect(lambda direction, text: trace.append((direction, text)))
    worker.connect_device(device, 115200)
    try:
        os.write(master, b"start\nwait\n")
        qtbot.waitUntil(lambda: worker._port.in_waiting == len(b"start\nwait\n"))
        worker._ready_at = monotonic() - 1
        worker._poll()
        assert worker.engine.connected
        worker.submit("M114\nM115", "First")
        worker.submit("M105", "Accidental click")
        worker.submit("M119", "Third")
        accidental = worker.engine.blocks[1].id
        worker.cancel(accidental)
        assert read_available(master) == b"M114\n"
        os.write(master, b"X:0 Y:0 Z:0\r\nwait\nok")
        qtbot.waitUntil(lambda: worker._port.in_waiting == len(b"X:0 Y:0 Z:0\r\nwait\nok"))
        worker._poll()
        assert read_available(master) == b""
        os.write(master, b"\n")
        qtbot.waitUntil(lambda: worker._port.in_waiting == 1)
        worker._poll()
        assert read_available(master) == b"M115\n"
        os.write(master, b"ok\n")
        qtbot.waitUntil(lambda: worker._port.in_waiting == 3)
        worker._poll()
        assert read_available(master) == b"M119\n"
        worker.disconnect_device()
        assert worker.engine.blocks[-1].status == "uncertain"
        assert ("RX", "wait\n") in trace
        assert ("RX", "X:0 Y:0 Z:0\r\n") in trace
        assert ("TX", "M105\n") not in trace
    finally:
        worker.stop()


def test_controller_thread_reconnect_and_clean_shutdown(qtbot, terminal):
    master, device = terminal
    controller = Controller()
    trace = []
    blocks = []
    accepted = []
    rejected = []
    controller.exchange.connect(lambda direction, text: trace.append((direction, text)))
    controller.queue_changed.connect(lambda values: blocks.append(values))
    controller.submission_accepted.connect(accepted.append)
    controller.submission_rejected.connect(lambda request_id, message: rejected.append((request_id, message)))
    try:
        controller.connect_device(device, 115200)
        qtbot.waitUntil(lambda: controller.connected, timeout=4000)
        invalid_request = controller.submit("M114é", "Invalid query")
        qtbot.waitUntil(lambda: bool(rejected))
        assert rejected[0][0] == invalid_request
        assert "ASCII" in rejected[0][1]
        assert read_available(master) == b""
        first_request = controller.submit("M114\nM115", "Query")
        qtbot.waitUntil(lambda: ("TX", "M114\n") in trace)
        qtbot.waitUntil(lambda: first_request in accepted)
        assert read_available(master) == b"M114\n"
        controller.disconnect_device()
        qtbot.waitUntil(lambda: not controller.connected)
        qtbot.waitUntil(lambda: bool(blocks) and blocks[-1][0].status == "uncertain")
        controller.connect_device(device, 115200)
        qtbot.waitUntil(lambda: controller.connected, timeout=4000)
        assert read_available(master) == b""
        second_request = controller.submit("M119", "New query")
        assert second_request != first_request
        qtbot.waitUntil(lambda: ("TX", "M119\n") in trace)
        qtbot.waitUntil(lambda: second_request in accepted)
        assert invalid_request not in accepted
        os.write(master, b"ok\n")
        qtbot.waitUntil(lambda: blocks[-1][-1].status == "completed")
        assert ("TX", "M114\n") in trace
        assert ("TX", "M115\n") not in trace
    finally:
        controller.shutdown()
        controller.shutdown()
    assert not controller._thread.isRunning()


def test_worker_recovers_after_open_failure(qapp, terminal):
    _, device = terminal
    worker = SerialWorker()
    notices = []
    worker.notice.connect(notices.append)
    worker.connect_device("/dev/does-not-exist-dexarm", 115200)
    assert not worker.engine.connected
    assert notices and "Could not open" in notices[-1]
    worker.connect_device(device, 115200)
    try:
        worker._ready_at = monotonic() - 1
        worker._poll()
        assert worker.engine.connected
    finally:
        worker.stop()


def test_manual_editor_queue_admission_and_history_with_serial_worker(qtbot, terminal, tmp_path):
    from PySide6.QtCore import Qt

    from dexarm_pick_sort.storage import Settings, SettingsStore
    from dexarm_pick_sort.ui import MainWindow

    master, device = terminal
    controller = Controller()
    window = MainWindow(Settings(), SettingsStore(tmp_path / "settings.json"), controller)
    qtbot.addWidget(window)
    window.show()
    try:
        controller.connect_device(device, 115200)
        qtbot.waitUntil(lambda: window.send_button.isEnabled(), timeout=4000)
        window.command_editor.setPlainText("M114é")
        qtbot.keyClick(window.command_editor, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: "ASCII" in window.notice_label.text())
        assert window.command_editor.toPlainText() == "M114é"
        assert window.queue_table.rowCount() == 0
        assert read_available(master) == b""

        window.command_editor.setPlainText("M114\nM115")
        qtbot.keyClick(window.command_editor, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: window.command_editor.toPlainText() == "")
        assert window.queue_table.item(0, 0).text() == "M114"
        assert read_available(master) == b"M114\n"
        qtbot.keyClick(window.command_editor, Qt.Key.Key_Up)
        assert window.command_editor.toPlainText() == "M114\nM115"

        os.write(master, b"ok\n")
        qtbot.waitUntil(lambda: any(entry.direction == "TX" and entry.text == "M115\n"
                                  for entry in window.trace_entries))
        os.write(master, b"ok\n")
        qtbot.waitUntil(lambda: window.queue_table.item(0, 1).text() == "completed")
        assert "All commands" not in window.notice_label.text()
        assert "Acknowledgements do not confirm" not in window.notice_label.text()
    finally:
        window.close()


def test_module_error_waits_for_ack_then_accepts_manual_recovery(qtbot, terminal):
    master, device = terminal
    worker = SerialWorker()
    trace = []
    notices = []
    worker.exchange.connect(lambda direction, text: trace.append((direction, text)))
    worker.notice.connect(notices.append)
    worker.connect_device(device, 115200)
    try:
        worker._ready_at = monotonic() - 1
        worker._poll()
        worker.submit("M888 P6", "Rotary selection")
        assert read_available(master) == b"M888 P6\n"
        error = b"receive time out......\r\n\r\nERROR:send font model cmd fail!!!\r\n\r\n"
        os.write(master, error)
        qtbot.waitUntil(lambda: worker._port.in_waiting == len(error))
        worker._poll()
        assert worker.engine.fault is None
        assert worker.engine.blocks[0].completed == 0
        assert worker.engine.blocks[0].errors == 1
        # A recovery command can be queued, but the error is not itself an ACK.
        worker.submit("M114", "Manual diagnostic")
        assert read_available(master) == b""
        os.write(master, b"ok\nwait\n")
        qtbot.waitUntil(lambda: worker._port.in_waiting == 8)
        worker._poll()
        assert read_available(master) == b"M114\n"
        assert worker.engine.blocks[0].status == "completed_with_errors"
        reply = b"X:150.00 Y:-44.86 Z:1.67 E:0.00\nok\n"
        os.write(master, reply)
        qtbot.waitUntil(lambda: worker._port.in_waiting == len(reply))
        worker._poll()
        assert worker.engine.blocks[1].status == "completed"
        assert worker.engine.fault is None
        assert ("RX", "ERROR:send font model cmd fail!!!\r\n") in trace
        assert any(notice.startswith("Firmware command error:") for notice in notices)
    finally:
        worker.stop()


def test_unplug_discards_pending_and_allows_different_port(qtbot, terminal):
    import pty

    master, slave = pty.openpty()
    worker = SerialWorker()
    notices = []
    connections = []
    worker.notice.connect(notices.append)
    worker.connection_changed.connect(lambda connected, _: connections.append(connected))
    worker.connect_device(os.ttyname(slave), 115200)
    worker._ready_at = monotonic() - 1
    worker._poll()
    worker.submit("M114\nM115", "Interrupted queries")
    os.close(master)
    os.close(slave)
    try:
        worker._poll()
        assert not worker.engine.connected
        assert connections[-1] is False
        assert worker.engine.blocks[0].status == "uncertain"
        assert worker.engine.blocks[0].remaining == 0
        assert any("connection lost" in notice for notice in notices)
        next_master, next_device = terminal
        worker.connect_device(next_device, 115200)
        worker._ready_at = monotonic() - 1
        worker._poll()
        assert worker.engine.connected
        assert read_available(next_master) == b""
        worker.submit("M119", "New connection")
        assert read_available(next_master) == b"M119\n"
    finally:
        worker.stop()
