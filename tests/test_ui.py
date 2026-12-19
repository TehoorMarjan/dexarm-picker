"""UI behavior tests use a signal-only controller and never open a serial port."""

import os
from itertools import count
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPalette, QTextCursor
from PySide6.QtWidgets import QDialog, QLabel

from dexarm_pick_sort.storage import Macro, Settings
from dexarm_pick_sort.ui import MacroButton, MacroDialog, MainWindow


class FakeController(QObject):
    ports_changed = Signal(object)
    connection_changed = Signal(bool, str)
    connection_health_changed = Signal(str, str)
    exchange = Signal(str, str)
    queue_changed = Signal(object)
    state_changed = Signal(bool, str)
    notice = Signal(str)
    submission_accepted = Signal(str)
    submission_rejected = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.connected = False
        self.connection_health = "disconnected"
        for name in ("refresh_ports", "connect_device", "disconnect_device", "submit",
                     "cancel", "pause", "resume", "shutdown"):
            setattr(self, name, Mock())
        request_ids = count()
        self.submit.side_effect = lambda *_args: f"request-{next(request_ids)}"


@pytest.fixture
def desk(qtbot):
    controller = FakeController()
    settings = Settings([Macro(str(i), f"Macro {i}", f"G0 X{i}") for i in range(10)])
    store = Mock()
    window = MainWindow(settings, store, controller)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: len(window._macro_buttons) == 10)
    return window, controller, store


def test_enter_enqueues_entire_batch_shift_enter_only_adds_newline(desk, qtbot):
    window, controller, _store = desk
    editor = window.command_editor
    editor.setPlainText("G0 X10")
    editor.moveCursor(editor.textCursor().MoveOperation.End)
    qtbot.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    qtbot.keyClicks(editor, "M114")
    controller.submit.assert_not_called()
    controller.connection_changed.emit(True, "Connected")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    controller.submit.assert_called_once_with("G0 X10\nM114", "G0 X10")
    # Neither a robot reply nor an unrelated admission may erase this draft.
    controller.exchange.emit("RX", "ok\n")
    controller.submission_accepted.emit("unrelated")
    assert editor.toPlainText() == "G0 X10\nM114"
    controller.submission_accepted.emit("request-0")
    assert editor.toPlainText() == ""
    qtbot.keyClick(editor, Qt.Key.Key_Up)
    assert editor.toPlainText() == "G0 X10\nM114"


def test_rejected_or_failed_submission_preserves_draft_and_is_not_in_history(desk, qtbot):
    window, controller, _store = desk
    controller.connection_changed.emit(True, "Connected")
    draft = "\n  ; inspect position\nM114"
    window.command_editor.setPlainText(draft)
    qtbot.keyClick(window.command_editor, Qt.Key.Key_Return)
    controller.submit.assert_called_once_with(draft, "; inspect position")
    controller.submission_rejected.emit("request-0", "Invalid command")
    controller.notice.emit("Invalid command")
    controller.submission_accepted.emit("request-0")  # A stale result cannot clear text.
    assert window.command_editor.toPlainText() == draft
    assert window.command_editor.history == []
    assert window.notice_label.text() == "Invalid command"
    controller.submit.side_effect = ValueError("Admission unavailable")
    qtbot.keyClick(window.command_editor, Qt.Key.Key_Return)
    assert window.command_editor.toPlainText() == draft
    assert window.command_editor.history == []
    assert "Admission unavailable" in window.notice_label.text()


def test_late_admission_keeps_new_edits_even_if_the_text_matches_original(desk, qtbot):
    window, controller, _store = desk
    controller.connection_changed.emit(True, "Connected")
    editor = window.command_editor
    editor.setPlainText("M114")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    editor.setPlainText("M115")
    editor.setPlainText("M114")
    controller.submission_accepted.emit("request-0")
    assert editor.toPlainText() == "M114"
    assert editor.history == ["M114"]
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    editor.setPlainText("New unsent draft")
    controller.submission_accepted.emit("request-1")
    assert editor.toPlainText() == "New unsent draft"
    assert editor.history == ["M114", "M114"]


def test_history_recall_keeps_multiline_navigation_and_restores_unsent_draft(desk, qtbot):
    window, controller, _store = desk
    controller.connection_changed.emit(True, "Connected")
    editor = window.command_editor
    submissions = ["G0 X1\nM114", "M115\nM105"]
    for index, code in enumerate(submissions):
        editor.setPlainText(code)
        qtbot.keyClick(editor, Qt.Key.Key_Return)
        controller.submission_accepted.emit(f"request-{index}")
    draft = "; unsent draft\nG0 Y1"
    editor.setPlainText(draft)
    editor.moveCursor(QTextCursor.MoveOperation.End)
    qtbot.keyClick(editor, Qt.Key.Key_Up)
    assert editor.toPlainText() == draft  # Ordinary movement within a multiline draft.
    assert editor.textCursor().blockNumber() == 0
    qtbot.keyClick(editor, Qt.Key.Key_Up)
    assert editor.toPlainText() == submissions[1]
    qtbot.keyClick(editor, Qt.Key.Key_Up)
    assert editor.toPlainText() == submissions[0]
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    assert editor.toPlainText() == submissions[0]  # Move within the recalled batch.
    assert editor.textCursor().blockNumber() == 1
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    assert editor.toPlainText() == submissions[1]
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    assert editor.toPlainText() == draft
    editor.selectAll()
    qtbot.keyClick(editor, Qt.Key.Key_Up)
    assert editor.toPlainText() == draft  # Selection navigation must not recall history.
    assert controller.submit.call_count == 2


def test_history_does_not_replace_wrapped_visual_line_navigation(desk, qtbot):
    window, _controller, _store = desk
    editor = window.command_editor
    editor.remember_submission("M114")
    draft = "a long unsent command " * 30
    editor.setPlainText(draft)
    editor.moveCursor(QTextCursor.MoveOperation.End)
    assert editor.textCursor().block().layout().lineCount() > 1
    qtbot.keyClick(editor, Qt.Key.Key_Up)
    assert editor.toPlainText() == draft


def test_compact_direct_macros_and_overflow_submit_in_order(desk, qtbot):
    window, controller, _store = desk
    window.settings.macros = [Macro(str(index), f"Macro {index}", f"G0 X{index}") for index in range(40)]
    window._render_macros()
    count = len(window._macro_buttons)
    assert 8 <= count < 40
    assert all(button.isVisible() for button in window._macro_buttons)
    assert all(button.width() <= 180 for button in window._macro_buttons)
    assert all(button.height() == button.sizeHint().height() for button in window._macro_buttons)
    assert all(button.isEnabled() for button in window._macro_buttons)
    qtbot.mouseClick(window._macro_buttons[3], Qt.MouseButton.LeftButton)
    controller.submit.assert_not_called()
    actions = window.more_macros_button.menu().actions()
    assert [action.text() for action in actions] == [f"Macro {index}" for index in range(count, 40)]
    controller.connection_changed.emit(True, "Connected")
    qtbot.mouseClick(window._macro_buttons[3], Qt.MouseButton.LeftButton)
    actions[1].trigger()
    assert controller.submit.call_args_list[0].args == ("G0 X3", "Macro 3")
    assert controller.submit.call_args_list[1].args == (f"G0 X{count + 1}", f"Macro {count + 1}")


def test_macro_ampersands_are_literal_only_in_native_labels(desk, qtbot):
    window, controller, _store = desk
    names = ["Pump & release", "A&&B", "&", "&&&"]
    names.extend(f"Macro {index}" for index in range(40))
    names.append("Last && & macro")
    window.settings.macros = [Macro(str(index), name, f"G0 X{index}") for index, name in enumerate(names)]
    window._render_macros()
    for button in window._macro_buttons:
        raw_name = names[int(button.property("macro_id"))]
        assert button.text() == raw_name.replace("&", "&&")
        assert button.accessibleName() == raw_name
        assert button.shortcut().isEmpty()
        assert raw_name in button.toolTip()
    actions = window.more_macros_button.menu().actions()
    for action in actions:
        raw_name = names[int(action.data())]
        assert action.text() == raw_name.replace("&", "&&")
        assert QKeySequence.mnemonic(action.text()).isEmpty()
        assert raw_name in action.toolTip()
    dialog = MacroDialog(window.settings.macros, window)
    qtbot.addWidget(dialog)
    assert dialog.list.item(0).text() == "Pump & release"
    assert dialog.name.text() == "Pump & release"
    dialog.list.setCurrentRow(1)
    assert dialog.name.text() == "A&&B"
    controller.connection_changed.emit(True, "Ready")
    qtbot.mouseClick(window._macro_buttons[0], Qt.MouseButton.LeftButton)
    actions[-1].trigger()
    assert controller.submit.call_args_list[0].args == ("G0 X0", "Pump & release")
    assert controller.submit.call_args_list[1].args == (f"G0 X{len(names) - 1}", "Last && & macro")
    assert [macro.name for macro in window.settings.macros] == names


def test_macros_reflow_into_two_rows_on_resize_and_font_change_without_duplicates(desk, qtbot):
    window, _controller, _store = desk
    window.settings.macros = [Macro(str(index), f"Macro {index}", f"G0 X{index}") for index in range(80)]
    window._render_macros()
    cached_buttons = list(window._macro_button_cache)
    menu = window.more_macros_button.menu()

    def assert_geometry_and_order():
        visible = window._macro_buttons
        assert len({button.y() for button in visible}) == 2
        for index, button in enumerate(visible):
            assert window.macro_panel.rect().contains(button.geometry())
            assert button.width() <= 180
            assert all(not button.geometry().intersects(other.geometry()) for other in visible[index + 1:])
        ids = [button.property("macro_id") for button in visible] + [action.data() for action in menu.actions()]
        assert ids == [str(index) for index in range(80)]
        assert window._macro_button_cache == cached_buttons
        assert len(window.macro_panel.findChildren(MacroButton)) == 80
        assert window.more_macros_button.menu() is menu

    window.resize(1020, 900)
    qtbot.waitUntil(lambda: not window._macro_reflow_pending and window.macro_panel.width() < 1020)
    narrow_count = len(window._macro_buttons)
    assert narrow_count >= 8
    assert_geometry_and_order()
    window.resize(1800, 900)
    qtbot.waitUntil(lambda: len(window._macro_buttons) > narrow_count)
    wide_count = len(window._macro_buttons)
    assert_geometry_and_order()
    font = QFont(window.macro_panel.font())
    font.setPointSize(font.pointSize() + 8)
    window.macro_panel.setFont(font)
    qtbot.waitUntil(lambda: len(window._macro_buttons) < wide_count)
    assert_geometry_and_order()


def test_health_badge_tracks_rx_health_independently_of_readiness_and_theme(desk, qtbot):
    window, controller, _store = desk
    palette = QPalette(window.palette())
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#dae1e8"))
    window.setPalette(palette)
    themed_color = window.connection_status.palette().color(QPalette.ColorRole.WindowText)
    assert window.connection_status.text() == "● Disconnected"
    assert window.connection_status.styleSheet() == ""
    controller.connection_health_changed.emit("waiting", "Serial port opened; awaiting device traffic")
    assert window.connection_status.text() == "● Waiting for reply"
    assert "#c47f17" in window.connection_status.styleSheet()
    assert window.connect_button.text() == "Disconnect"
    assert not window.port_combo.isEnabled()
    assert not window.baud_combo.isEnabled()
    assert not window.send_button.isEnabled()
    qtbot.mouseClick(window.connect_button, Qt.MouseButton.LeftButton)
    controller.disconnect_device.assert_called_once()
    controller.connect_device.assert_not_called()
    # First RX can precede protocol readiness; readiness must not recolor the badge.
    controller.connection_health_changed.emit("connected", "Received device traffic")
    assert window.connection_status.text() == "● Connected"
    assert "#2e9d50" in window.connection_status.styleSheet()
    assert not window.send_button.isEnabled()
    controller.connection_changed.emit(False, "Still initializing")
    assert window.connection_status.text() == "● Connected"
    controller.connection_changed.emit(True, "Ready")
    controller.connection_health_changed.emit("waiting", "No bytes received recently")
    assert window.send_button.isEnabled()  # A quiet device must still accept recovery commands.
    assert window.connection_status.text() == "● Waiting for reply"
    window.command_editor.setPlainText("M114")
    qtbot.keyClick(window.command_editor, Qt.Key.Key_Return)
    controller.submit.assert_called_once_with("M114", "M114")
    controller.connection_health_changed.emit("connected", "Reply received")
    assert "#2e9d50" in window.connection_status.styleSheet()
    controller.connection_changed.emit(False, "Disconnected")
    controller.connection_health_changed.emit("disconnected", "Serial port closed")
    assert window.connection_status.text() == "● Disconnected"
    assert window.connection_status.styleSheet() == ""
    assert window.connection_status.palette().color(QPalette.ColorRole.WindowText) == themed_color
    assert window.port_combo.isEnabled()
    assert window.connect_button.text() == "Connect"


@pytest.mark.parametrize("faulted", [False, True])
def test_right_click_edits_correct_macro_offline_or_faulted_and_cancel_is_safe(desk, qtbot, monkeypatch, faulted):
    window, controller, store = desk
    if faulted:
        controller.connection_changed.emit(True, "Connected")
        controller.state_changed.emit(True, "Device fault")
    original = list(window.settings.macros)
    selected_ids = []

    def cancel_editor(dialog):
        selected_ids.append(dialog.macros[dialog.list.currentRow()].id)
        dialog.name.setText("Cancelled edit")
        dialog._update_current()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(MacroDialog, "exec", cancel_editor)
    assert window._macro_buttons[6].isEnabled()
    qtbot.mouseClick(window._macro_buttons[6], Qt.MouseButton.RightButton)
    assert selected_ids == ["6"]
    assert window.settings.macros == original
    controller.submit.assert_not_called()
    store.save.assert_not_called()


def test_right_click_macro_save_uses_existing_persistence(desk, qtbot, monkeypatch):
    window, controller, store = desk

    def save_editor(dialog):
        assert dialog.list.currentRow() == 4
        dialog.name.setText("Edited macro")
        dialog._update_current()
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(MacroDialog, "exec", save_editor)
    qtbot.mouseClick(window._macro_buttons[4], Qt.MouseButton.RightButton)
    assert window.settings.macros[4] == Macro("4", "Edited macro", "G0 X4")
    store.save.assert_called_once_with(window.settings)
    controller.submit.assert_not_called()


def test_queue_cancel_targets_one_selected_batch_and_fault_cannot_resume(desk, qtbot):
    window, controller, _store = desk
    controller.connection_changed.emit(True, "Connected")
    controller.queue_changed.emit((
        SimpleNamespace(id="a", label="First", total=3, completed=1, remaining=1, status="running"),
        SimpleNamespace(id="b", label="Second", total=2, completed=0, remaining=2, status="queued"),
    ))
    window.queue_table.selectRow(1)
    qtbot.mouseClick(window.cancel_button, Qt.MouseButton.LeftButton)
    controller.cancel.assert_called_once_with("b")
    window.queue_table.selectRow(0)
    assert not window.cancel_button.isEnabled()  # Only an in-flight command remains.
    controller.state_changed.emit(True, "Acknowledgment timed out")
    assert not window.pause_button.isEnabled()
    assert not window.send_button.isEnabled()
    window._toggle_pause()
    controller.resume.assert_not_called()
    assert "Reconnect" in window.notice_label.text()


def test_queue_follows_new_ids_during_rollover_but_not_ack_updates(desk, qtbot):
    window, controller, _store = desk

    def batch(index, completed=0):
        return SimpleNamespace(id=str(index), label=f"Batch {index}", total=2,
                               completed=completed, remaining=2 - completed, status="queued")

    controller.queue_changed.emit(tuple(batch(index) for index in range(200)))
    scrollbar = window.queue_table.verticalScrollBar()
    qtbot.waitUntil(lambda: scrollbar.maximum() > 0)
    assert window.queue_table.visualItemRect(window.queue_table.item(199, 0)).intersects(
        window.queue_table.viewport().rect()
    )
    window.queue_table.selectRow(5)
    scrollbar.setValue(0)
    controller.queue_changed.emit(tuple(batch(index, int(index == 5)) for index in range(200)))
    assert scrollbar.value() == 0
    assert window._selected_batch() == "5"
    # Same row count, but a new ID at the end must still bring the newest batch into view.
    controller.queue_changed.emit(tuple(batch(index) for index in range(1, 201)))
    assert window._selected_batch() == "5"
    assert scrollbar.value() > 0
    assert window.queue_table.visualItemRect(window.queue_table.item(199, 0)).intersects(
        window.queue_table.viewport().rect()
    )
    scrollbar.setValue(0)
    controller.queue_changed.emit(tuple(batch(index, int(index == 200)) for index in range(1, 201)))
    assert scrollbar.value() == 0
    assert window._selected_batch() == "5"


def test_recoverable_command_error_stays_visible_and_allows_manual_recovery(desk, qtbot):
    window, controller, _store = desk
    controller.connection_changed.emit(True, "Connected")
    controller.queue_changed.emit((SimpleNamespace(
        id="failed", label="Move", total=1, completed=1, remaining=0,
        status="completed_with_errors", errors=1,
    ),))
    controller.state_changed.emit(False, "")
    controller.notice.emit("ERROR: position outside range")

    assert window.queue_table.horizontalHeaderItem(2).text() == "Acknowledged"
    status = window.queue_table.item(0, 1)
    assert status.text() == "completed with errors"
    assert "1 command error" in status.toolTip()
    assert status.foreground().color().name() == "#c23838"
    assert status.font().bold()
    assert window.send_button.isEnabled()
    assert all(button.isEnabled() for button in window._macro_buttons)
    assert window.more_macros_button.isEnabled()
    assert window.notice_label.isVisible()
    assert "ERROR" in window.notice_label.text()

    window.command_editor.setPlainText("M114")
    qtbot.keyClick(window.command_editor, Qt.Key.Key_Return)
    controller.submit.assert_called_once_with("M114", "M114")
    controller.resume.assert_not_called()
    assert window.queue_table.item(0, 1).text() == "completed with errors"


def test_trace_keeps_raw_wait_and_error_across_reconnect_and_visual_cap(desk, monkeypatch, tmp_path):
    window, controller, _store = desk
    window.trace.setMaximumBlockCount(3)
    exchanges = [("TX", "G0 X1\n"), ("RX", "wait\r\n"), ("RX", "ok\n"),
                 ("RX", "error: rejected\r\n"), ("INFO", "last message")]
    for direction, text in exchanges:
        controller.exchange.emit(direction, text)
    controller.connection_changed.emit(False, "Disconnected")
    controller.connection_changed.emit(True, "Connected again")
    assert not window.notice_label.isVisible()
    assert window.queue_status.text() == "Dispatch active"
    assert [(entry.direction, entry.text) for entry in window.trace_entries] == exchanges
    assert window.trace.document().blockCount() <= 3
    destination = tmp_path / "trace.txt"
    monkeypatch.setattr("dexarm_pick_sort.ui.QFileDialog.getSaveFileName",
                        lambda *_args: (str(destination), ""))
    window._save_trace()
    exported = destination.read_bytes()
    assert b"RX wait\r\n" in exported
    assert b"RX error: rejected\r\n" in exported
    assert b"TX G0 X1\n" in exported


def trace_payloads(window):
    return [(parts[1], parts[2].strip()) for line in window.trace.toPlainText().splitlines()
            if len(parts := line.split(maxsplit=2)) == 3]


def test_wait_filter_changes_old_and_new_rx_lines_only_and_keeps_raw_export(desk, qtbot, monkeypatch, tmp_path):
    window, controller, _store = desk
    assert window.show_wait_checkbox.isChecked()
    controller.exchange.emit("RX", "wait\r\nWAIT\n  WaIt  \r\nwait for heater\nok\nerror: no\n")
    controller.exchange.emit("TX", "wait\n")
    controller.exchange.emit("INFO", "wait\n")
    original_view = window.trace.toPlainText()
    original_entries = list(window.trace_entries)

    qtbot.mouseClick(window.show_wait_checkbox, Qt.MouseButton.LeftButton)
    assert trace_payloads(window) == [
        ("RX", "wait for heater"), ("RX", "ok"), ("RX", "error: no"),
        ("TX", "wait"), ("INFO", "wait"),
    ]
    error_cursor = window.trace.document().find("error: no")
    assert error_cursor.charFormat().foreground().color().name() == "#c23838"
    assert window.trace_entries == original_entries
    controller.exchange.emit("RX", " \twAiT \r\nwait for operator\n")
    assert trace_payloads(window)[-1] == ("RX", "wait for operator")
    assert len(trace_payloads(window)) == 6
    assert len(window.trace_entries) == 4

    destination = tmp_path / "hidden-waits.txt"
    monkeypatch.setattr("dexarm_pick_sort.ui.QFileDialog.getSaveFileName",
                        lambda *_args: (str(destination), ""))
    window._save_trace()
    assert b"wait\r\nWAIT\n  WaIt  \r\n" in destination.read_bytes()
    assert b" \twAiT \r\n" in destination.read_bytes()
    qtbot.mouseClick(window.show_wait_checkbox, Qt.MouseButton.LeftButton)
    assert window.trace.toPlainText().startswith(original_view)
    assert len(window.trace_entries) == 4  # Rebuilding never duplicates raw traffic.


def test_wait_filter_rebuild_obeys_visible_line_cap(desk):
    window, controller, _store = desk
    window.trace.setMaximumBlockCount(3)
    for index in range(8):
        controller.exchange.emit("RX", "wait\n" if index % 2 == 0 else f"message {index}\n")
    window.show_wait_checkbox.setChecked(False)
    assert trace_payloads(window) == [("RX", "message 3"), ("RX", "message 5"), ("RX", "message 7")]
    window.show_wait_checkbox.setChecked(True)
    assert trace_payloads(window) == [("RX", "message 5"), ("RX", "wait"), ("RX", "message 7")]
    assert window.trace.document().blockCount() == 3
    assert len(window.trace_entries) == 8


def test_clear_log_resets_memory_only_and_preserves_filter_and_controls(desk, qtbot, monkeypatch, tmp_path):
    window, controller, store = desk
    controller.connection_changed.emit(True, "Connected")
    controller.queue_changed.emit((SimpleNamespace(
        id="queued", label="Retained batch", total=2, completed=0, remaining=2, status="queued",
    ),))
    window.command_editor.setPlainText("Unsent draft")
    window.show_wait_checkbox.setChecked(False)
    controller.exchange.emit("RX", "before clear\nwait\n")
    original_macros = list(window.settings.macros)
    destination = tmp_path / "saved.txt"
    destination.write_text("Previously saved trace", encoding="utf-8")

    qtbot.mouseClick(window.clear_log_button, Qt.MouseButton.LeftButton)
    assert window.trace_entries == []
    assert window.trace.toPlainText() == ""
    assert window.trace_count.text() == "0 exchanges"
    assert destination.read_text(encoding="utf-8") == "Previously saved trace"
    assert window.command_editor.toPlainText() == "Unsent draft"
    assert window.queue_table.item(0, 0).text() == "Retained batch"
    assert window.settings.macros == original_macros
    assert not window.show_wait_checkbox.isChecked()
    assert window.send_button.isEnabled()
    for method in (controller.submit, controller.cancel, controller.pause, controller.resume,
                   controller.disconnect_device, controller.shutdown, store.save):
        method.assert_not_called()

    controller.connection_changed.emit(False, "Disconnected")
    controller.connection_changed.emit(True, "Connected again")
    assert not window.show_wait_checkbox.isChecked()
    controller.exchange.emit("RX", "wait\n")
    assert window.trace.toPlainText() == ""
    assert window.trace_count.text() == "1 exchange"
    controller.exchange.emit("RX", "after clear\n")
    assert trace_payloads(window) == [("RX", "after clear")]
    assert window.trace_count.text() == "2 exchanges"
    monkeypatch.setattr("dexarm_pick_sort.ui.QFileDialog.getSaveFileName",
                        lambda *_args: (str(destination), ""))
    window._save_trace()
    exported = destination.read_text(encoding="utf-8")
    assert "before clear" not in exported
    assert "after clear" in exported
    assert "RX wait" in exported


def test_macro_dialog_edits_a_copy_and_reorders_without_sending(desk, qtbot):
    window, controller, _store = desk
    original = list(window.settings.macros)
    dialog = MacroDialog(window.settings.macros, window)
    qtbot.addWidget(dialog)
    dialog.name.setText("Changed locally")
    dialog._update_current()
    dialog._move(1)
    assert dialog.macros[1].name == "Changed locally"
    dialog.reject()
    assert window.settings.macros == original
    controller.submit.assert_not_called()


def test_static_instruction_labels_are_removed_but_placeholders_and_errors_remain(desk, qtbot):
    window, controller, _store = desk
    forbidden = ("Enter to enqueue", "Pause and cancel affect", "View: latest", "Click a macro")
    assert not any(any(text in label.text() for text in forbidden) for label in window.findChildren(QLabel))
    assert not window.macro_hint.isVisible()
    assert window.command_editor.placeholderText()
    assert window.statusBar().currentMessage() == ""
    dialog = MacroDialog(window.settings.macros, window)
    qtbot.addWidget(dialog)
    assert not any("Editing a macro never sends" in label.text() for label in dialog.findChildren(QLabel))
    assert dialog.name.placeholderText()
    assert dialog.code.placeholderText()

    controller.notice.emit("Actual device error")
    controller.connection_changed.emit(False, "Opening device")
    controller.connection_changed.emit(True, "Connected")
    assert window.notice_label.text() == "Actual device error"
    window.settings.macros = []
    window._render_macros()
    assert window.macro_hint.isVisible()
    assert "No macros" in window.macro_hint.text()


def test_manual_port_and_baud_persist_on_connect_and_save_failures_stay_visible(desk):
    window, controller, store = desk
    window.port_combo.setCurrentText("/dev/example")
    controller.ports_changed.emit([("/dev/other", "Other device")])
    assert window.port_combo.currentText() == "/dev/example"
    window.baud_combo.setCurrentText("250000")
    window._toggle_connection()
    controller.connect_device.assert_called_once_with("/dev/example", 250000)
    assert window.settings.device == "/dev/example"
    assert window.settings.baudrate == 250000
    store.save.assert_called()
    store.save.side_effect = OSError("read-only directory")
    assert not window._save_settings()
    assert "read-only directory" in window.notice_label.text()
    # Teardown closes the window; avoid a user-facing settings dialog in the test.
    store.save.side_effect = None
