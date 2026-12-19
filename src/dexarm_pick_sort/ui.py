"""Qt interface for manually operating and observing a DexArm.

Only explicit button/keyboard actions enqueue commands.  The complete exchange
history stays in memory; the trace widget keeps a bounded number of text blocks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction, QBrush, QColor, QContextMenuEvent, QFontDatabase, QKeyEvent,
    QMouseEvent, QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .controller import Controller
from .storage import Macro, Settings, SettingsStore


class CommandEditor(QPlainTextEdit):
    """Batch editing with boundary-only navigation through admitted submissions."""

    send_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.edit_revision = 0
        self.history: list[str] = []
        self._history_index: int | None = None
        self._history_draft = ("", 0, 0)
        self.textChanged.connect(self._edited)

    def _edited(self) -> None:
        self.edit_revision += 1

    def remember_submission(self, text: str) -> None:
        self.history.append(text)
        del self.history[:-200]
        self._history_index = None

    def _at_history_boundary(self, previous: bool) -> bool:
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False
        block = cursor.block()
        visual_line = block.layout().lineForTextPosition(cursor.positionInBlock())
        if previous:
            return block.blockNumber() == 0 and visual_line.lineNumber() <= 0
        return (not block.next().isValid()
                and visual_line.lineNumber() >= block.layout().lineCount() - 1)

    def _recall(self, previous: bool) -> bool:
        if not self.history or (not previous and self._history_index is None):
            return False
        if self._history_index is None:
            cursor = self.textCursor()
            self._history_draft = (self.toPlainText(), cursor.position(), cursor.anchor())
            self._history_index = len(self.history)
        self._history_index = max(0, min(len(self.history), self._history_index + (-1 if previous else 1)))
        if self._history_index == len(self.history):
            text, position, anchor = self._history_draft
            self.setPlainText(text)
            cursor = self.textCursor()
            cursor.setPosition(anchor)
            cursor.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(cursor)
            self._history_index = None
        else:
            self.setPlainText(self.history[self._history_index])
            self.moveCursor(QTextCursor.MoveOperation.Start if previous else QTextCursor.MoveOperation.End)
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (event.modifiers() == Qt.KeyboardModifier.NoModifier
                and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)):
            previous = event.key() == Qt.Key.Key_Up
            if self._at_history_boundary(previous) and self._recall(previous):
                event.accept()
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.send_requested.emit()
                event.accept()
                return
        super().keyPressEvent(event)


class MacroButton(QPushButton):
    """Right click edits the macro while left click follows normal button behavior."""

    edit_requested = Signal()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            self.edit_requested.emit()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if event.reason() == QContextMenuEvent.Reason.Keyboard:
            self.edit_requested.emit()
        event.accept()


class MacroPanel(QWidget):
    """Notify the window when the available width or native button sizing changes."""

    reflow_requested = Signal()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.reflow_requested.emit()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange,
                            QEvent.Type.StyleChange):
            self.reflow_requested.emit()


class MacroDialog(QDialog):
    """Edit a local copy of the macro list without sending any commands."""

    def __init__(self, macros: list[Macro], parent: QWidget | None = None,
                 selected_id: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("Manage macros")
        self.resize(820, 520)
        self.macros = list(macros)
        self._selected = -1
        self._loading = False
        self.list = QListWidget()
        self.list.setMinimumWidth(210)
        self.list.currentRowChanged.connect(self._select)
        self.name = QLineEdit()
        self.name.setPlaceholderText("A short, descriptive name")
        self.code = QPlainTextEdit()
        self.code.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.code.setPlaceholderText("One G-code command per line")
        self.name.textEdited.connect(self._update_current)
        self.code.textChanged.connect(self._update_current)

        left = QVBoxLayout()
        left.addWidget(self.list)
        buttons = QHBoxLayout()
        for label, callback in (("Add", self._add), ("Remove", self._remove),
                                ("↑", lambda: self._move(-1)),
                                ("↓", lambda: self._move(1))):
            button = QPushButton(label)
            button.clicked.connect(callback)
            if label == "↑":
                button.setAccessibleName("Move macro up")
            elif label == "↓":
                button.setAccessibleName("Move macro down")
            buttons.addWidget(button)
        left.addLayout(buttons)
        form = QFormLayout()
        form.addRow("Name", self.name)
        form.addRow("Commands", self.code)
        right = QVBoxLayout()
        right.addLayout(form, 1)
        body = QHBoxLayout()
        body.addLayout(left, 1)
        body.addLayout(right, 2)
        footer = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                 QDialogButtonBox.StandardButton.Cancel)
        footer.accepted.connect(self.accept)
        footer.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(body, 1)
        layout.addWidget(footer)
        selected_row = next((row for row, macro in enumerate(self.macros) if macro.id == selected_id),
                            0 if self.macros else -1)
        self._reload(selected_row)

    def _reload(self, row: int) -> None:
        self._loading = True
        self.list.clear()
        for macro in self.macros:
            self.list.addItem(macro.name or "Untitled macro")
        self._loading = False
        self.list.setCurrentRow(row)
        if row < 0:
            self._select(-1)

    def _select(self, row: int) -> None:
        if self._loading:
            return
        self._selected = row
        self._loading = True
        valid = 0 <= row < len(self.macros)
        self.name.setEnabled(valid)
        self.code.setEnabled(valid)
        self.name.setText(self.macros[row].name if valid else "")
        self.code.setPlainText(self.macros[row].code if valid else "")
        self._loading = False

    def _update_current(self, *_args: object) -> None:
        if self._loading or not 0 <= self._selected < len(self.macros):
            return
        row = self._selected
        self.macros[row] = Macro(self.macros[row].id, self.name.text(), self.code.toPlainText())
        self.list.item(row).setText(self.name.text() or "Untitled macro")

    def _add(self) -> None:
        self.macros.append(Macro(uuid4().hex, "New macro", ""))
        self._reload(len(self.macros) - 1)
        self.name.setFocus()
        self.name.selectAll()

    def _remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            del self.macros[row]
            self._reload(min(row, len(self.macros) - 1))

    def _move(self, offset: int) -> None:
        row = self.list.currentRow()
        target = row + offset
        if 0 <= row < len(self.macros) and 0 <= target < len(self.macros):
            self.macros[row], self.macros[target] = self.macros[target], self.macros[row]
            self._reload(target)

    def accept(self) -> None:
        for row, macro in enumerate(self.macros):
            if not macro.name.strip() or not macro.code.strip():
                self.list.setCurrentRow(row)
                QMessageBox.warning(self, "Incomplete macro", "Every macro needs a name and commands.")
                return
        self.macros = [Macro(m.id, m.name.strip(), m.code) for m in self.macros]
        super().accept()


@dataclass(frozen=True)
class TraceEntry:
    timestamp: str
    direction: str
    text: str


class MainWindow(QMainWindow):
    """Main manual-control window; the controller owns serial communication."""

    TRACE_VISIBLE_BLOCKS = 6000

    def __init__(self, settings: Settings, store: SettingsStore, controller: Controller):
        super().__init__()
        self.settings = settings
        self.store = store
        self.controller = controller
        self.trace_entries: list[TraceEntry] = []
        self._connected = bool(controller.connected)
        self._connection_health = getattr(controller, "connection_health", "disconnected")
        self._port_open = self._connection_health != "disconnected"
        self._paused = False
        self._fault = ""
        self._blocks: dict[str, object] = {}
        self._pending_manual: dict[str, tuple[int, str]] = {}
        self._macro_buttons: list[QPushButton] = []
        self._macro_button_cache: list[MacroButton] = []
        self._macro_reflow_pending = False
        self._macro_menu_start: int | None = None
        self.setWindowTitle("DexArm · Control desk")
        self.resize(1280, 900)
        self.setMinimumSize(1020, 740)
        self._build_ui()
        self._build_menu()
        controller.ports_changed.connect(self._ports_changed)
        controller.connection_changed.connect(self._connection_changed)
        controller.connection_health_changed.connect(self._connection_health_changed)
        controller.exchange.connect(self._append_exchange)
        controller.queue_changed.connect(self._queue_changed)
        controller.state_changed.connect(self._state_changed)
        controller.notice.connect(self._notice)
        controller.submission_accepted.connect(self._submission_accepted)
        controller.submission_rejected.connect(self._submission_rejected)
        self._render_macros()
        self._connection_health_changed(self._connection_health, "")

    def _build_ui(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(20, 16, 20, 12)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        title = QLabel("DexArm")
        title_font = title.font()
        title_font.setPointSize(21)
        title_font.setBold(True)
        title.setFont(title_font)
        heading.addWidget(title)
        subtitle = QLabel("Control desk")
        heading.addWidget(subtitle)
        heading.addStretch()
        self.connection_status = QLabel("● Disconnected")
        self.connection_status.setTextFormat(Qt.TextFormat.PlainText)
        heading.addWidget(self.connection_status)
        layout.addLayout(heading)

        connection = QHBoxLayout()
        connection.addWidget(QLabel("Serial port"))
        self.port_combo = QComboBox()
        self.port_combo.setEditable(True)
        self.port_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.port_combo.setMinimumWidth(200)
        self.port_combo.setEditText(self.settings.device)
        self.port_combo.setAccessibleName("Serial port")
        self.port_combo.lineEdit().setPlaceholderText("Select or enter a device")
        connection.addWidget(self.port_combo, 1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.controller.refresh_ports)
        connection.addWidget(self.refresh_button)
        connection.addWidget(QLabel("Baud"))
        self.baud_combo = QComboBox()
        self.baud_combo.setEditable(True)
        self.baud_combo.addItems(["9600", "57600", "115200", "230400", "250000"])
        self.baud_combo.setCurrentText(str(self.settings.baudrate))
        self.baud_combo.setAccessibleName("Baud rate")
        self.baud_combo.setMaximumWidth(120)
        connection.addWidget(self.baud_combo)
        self.connect_button = QPushButton("Connect")
        self.connect_button.setMinimumWidth(110)
        self.connect_button.clicked.connect(self._toggle_connection)
        connection.addWidget(self.connect_button)
        layout.addLayout(connection)

        self.notice_label = QLabel()
        self.notice_label.setTextFormat(Qt.TextFormat.PlainText)
        self.notice_label.setWordWrap(True)
        self.notice_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notice_label.setVisible(False)
        layout.addWidget(self.notice_label)

        macros = QGroupBox("Macros")
        macro_layout = QVBoxLayout(macros)
        self.macro_panel = MacroPanel()
        self.macro_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.macro_panel.reflow_requested.connect(self._schedule_macro_reflow)
        macro_layout.addWidget(self.macro_panel)
        macro_footer = QHBoxLayout()
        self.macro_hint = QLabel()
        self.macro_hint.setWordWrap(True)
        macro_footer.addWidget(self.macro_hint)
        macro_footer.addStretch(1)
        self.more_macros_button = QToolButton()
        self.more_macros_button.setText("More macros")
        self.more_macros_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_macros_button.setMenu(QMenu(self.more_macros_button))
        macro_footer.addWidget(self.more_macros_button)
        manage = QPushButton("Manage macros…")
        manage.clicked.connect(lambda: self._manage_macros())
        macro_footer.addWidget(manage)
        macro_layout.addLayout(macro_footer)
        layout.addWidget(macros)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QSplitter(Qt.Orientation.Vertical)
        commands = QGroupBox("Command editor")
        command_layout = QVBoxLayout(commands)
        self.command_editor = CommandEditor()
        self.command_editor.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.command_editor.setPlaceholderText("One G-code command per line…")
        self.command_editor.setAccessibleName("G-code command editor")
        self.command_editor.setToolTip("Enter to enqueue; Shift+Enter for a new line. Up/Down at the editor boundaries recalls admitted submissions.")
        self.command_editor.setMinimumHeight(100)
        self.command_editor.send_requested.connect(self._send_commands)
        command_layout.addWidget(self.command_editor)
        command_footer = QHBoxLayout()
        command_footer.addStretch(1)
        self.send_button = QPushButton("Enqueue commands")
        self.send_button.clicked.connect(self._send_commands)
        command_footer.addWidget(self.send_button)
        command_layout.addLayout(command_footer)
        left.addWidget(commands)

        queue = QGroupBox("Command queue")
        queue_layout = QVBoxLayout(queue)
        queue_actions = QHBoxLayout()
        self.queue_status = QLabel("Idle")
        self.queue_status.setTextFormat(Qt.TextFormat.PlainText)
        self.queue_status.setWordWrap(True)
        queue_actions.addWidget(self.queue_status, 1)
        self.pause_button = QPushButton("Pause")
        self.pause_button.clicked.connect(self._toggle_pause)
        self.pause_button.setToolTip("Pause dispatch of unsent commands. Accepted motion may continue.")
        queue_actions.addWidget(self.pause_button)
        self.cancel_button = QPushButton("Cancel selected")
        self.cancel_button.clicked.connect(self._cancel_selected)
        self.cancel_button.setToolTip("Cancel only unsent commands in the selected batch. Accepted motion may continue.")
        queue_actions.addWidget(self.cancel_button)
        queue_layout.addLayout(queue_actions)
        self.queue_table = QTableWidget(0, 4)
        self.queue_table.setHorizontalHeaderLabels(["Batch", "Status", "Acknowledged", "Remaining"])
        self.queue_table.horizontalHeaderItem(2).setToolTip(
            "Acknowledged commands / total. An acknowledgment does not prove that motion has finished."
        )
        self.queue_table.horizontalHeaderItem(3).setToolTip(
            "Includes a command awaiting acknowledgment. Cancel removes only unsent commands."
        )
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.setAlternatingRowColors(True)
        self.queue_table.verticalHeader().hide()
        self.queue_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 4):
            self.queue_table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.itemSelectionChanged.connect(self._update_controls)
        self.queue_table.setMinimumHeight(130)
        queue_layout.addWidget(self.queue_table)
        left.addWidget(queue)
        left.setSizes([220, 290])
        splitter.addWidget(left)

        trace_group = QGroupBox("Serial trace")
        trace_layout = QVBoxLayout(trace_group)
        trace_actions = QHBoxLayout()
        self.trace_count = QLabel("0 exchanges")
        self.trace_count.setToolTip("Exchanges retained in memory, including hidden wait messages.")
        trace_actions.addWidget(self.trace_count, 1)
        self.show_wait_checkbox = QCheckBox("Show wait messages")
        self.show_wait_checkbox.setChecked(True)
        self.show_wait_checkbox.setToolTip("Show idle RX wait lines. Hidden lines remain available when saving the trace.")
        self.show_wait_checkbox.toggled.connect(self._rebuild_trace)
        trace_actions.addWidget(self.show_wait_checkbox)
        self.clear_log_button = QPushButton("Clear log")
        self.clear_log_button.setToolTip("Clear the displayed and in-memory log. This cannot be undone. Saved files are unaffected.")
        self.clear_log_button.clicked.connect(self._clear_trace)
        trace_actions.addWidget(self.clear_log_button)
        save_trace = QPushButton("Save trace…")
        save_trace.clicked.connect(self._save_trace)
        trace_actions.addWidget(save_trace)
        trace_layout.addLayout(trace_actions)
        self.trace = QPlainTextEdit()
        self.trace.setReadOnly(True)
        self.trace.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.trace.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.trace.setMaximumBlockCount(self.TRACE_VISIBLE_BLOCKS)
        self.trace.setAccessibleName("Timestamped serial exchange trace")
        self.trace.setToolTip("Latest 6,000 visible lines. Save includes all retained exchanges, including hidden waits.")
        trace_layout.addWidget(self.trace)
        splitter.addWidget(trace_group)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([570, 600])
        layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("File")
        save = QAction("Save trace…", self)
        save.setShortcut("Ctrl+S")
        save.triggered.connect(self._save_trace)
        file_menu.addAction(save)
        file_menu.addSeparator()
        close = QAction("Quit", self)
        close.setShortcut("Ctrl+Q")
        close.triggered.connect(self.close)
        file_menu.addAction(close)
        edit_menu = self.menuBar().addMenu("Macros")
        manage = QAction("Manage macros…", self)
        manage.setShortcut("Ctrl+M")
        manage.triggered.connect(lambda: self._manage_macros())
        edit_menu.addAction(manage)

    def _render_macros(self) -> None:
        for button in self._macro_button_cache:
            button.hide()
            button.deleteLater()
        self._macro_button_cache.clear()
        self._macro_menu_start = None
        for macro in self.settings.macros:
            # Native buttons and actions interpret '&' as a mnemonic marker.
            # Escape only those labels; stored names, tooltips, and submissions
            # keep the user's literal text.
            button = MacroButton(macro.name.replace("&", "&&"), self.macro_panel)
            button.setAccessibleName(macro.name)
            button.setProperty("macro_id", macro.id)
            button.setMaximumWidth(180)
            button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            button.setToolTip(f"Enqueue {macro.name}\nRight-click to edit\n\n{macro.code}")
            button.clicked.connect(lambda _checked=False, m=macro: self._submit(m.code, m.name))
            button.edit_requested.connect(lambda macro_id=macro.id: self._manage_macros(macro_id))
            self._macro_button_cache.append(button)
        self.macro_hint.setText("No macros yet. Add command sequences with Manage macros.")
        self.macro_hint.setVisible(not self.settings.macros)
        self._reflow_macros()
        self._update_controls()

    def _schedule_macro_reflow(self) -> None:
        if not self._macro_reflow_pending:
            self._macro_reflow_pending = True
            QTimer.singleShot(0, self._reflow_macros)

    def _reflow_macros(self) -> None:
        self._macro_reflow_pending = False
        available = self.macro_panel.contentsRect().width()
        spacing = 6
        height = max((button.sizeHint().height() for button in self._macro_button_cache), default=0)
        row = 0
        left = 0
        visible = []
        for button in self._macro_button_cache:
            width = min(180, button.sizeHint().width())
            if left and left + width > available:
                row += 1
                left = 0
            if row >= 2 or width > available:
                break
            button.setGeometry(left, row * (height + spacing), width, height)
            visible.append(button)
            left += width + spacing
        count = len(visible)
        for index, button in enumerate(self._macro_button_cache):
            button.setVisible(index < count)
        self._macro_buttons = visible
        target_height = (row + 1) * (height + spacing) - spacing if visible else 0
        # If the third row caused the loop to stop, only two rows were placed.
        target_height = min(2 * height + spacing, target_height) if visible else 0
        if self.macro_panel.height() != target_height:
            self.macro_panel.setFixedHeight(target_height)
        if count != self._macro_menu_start:
            self._macro_menu_start = count
            menu = self.more_macros_button.menu()
            menu.clear()
            for macro in self.settings.macros[count:]:
                action = menu.addAction(macro.name.replace("&", "&&"))
                action.setData(macro.id)
                action.setToolTip(f"{macro.name}\n\n{macro.code}")
                action.triggered.connect(lambda _checked=False, m=macro: self._submit(m.code, m.name))
        self.more_macros_button.setVisible(count < len(self.settings.macros))

    def _manage_macros(self, selected_id: str | None = None) -> None:
        dialog = MacroDialog(self.settings.macros, self, selected_id=selected_id)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.settings.macros = dialog.macros
            self._save_settings()
            self._render_macros()

    def _save_settings(self) -> bool:
        try:
            self.store.save(self.settings)
            return True
        except Exception as exc:
            self._notice(f"Could not save settings: {exc}")
            return False

    def _ports_changed(self, ports: object) -> None:
        selected = self.port_combo.currentText()
        self.port_combo.blockSignals(True)
        self.port_combo.clear()
        for device, description in ports:
            self.port_combo.addItem(device)
            self.port_combo.setItemData(self.port_combo.count() - 1, description, Qt.ItemDataRole.ToolTipRole)
        self.port_combo.setCurrentText(selected)
        self.port_combo.blockSignals(False)

    def _toggle_connection(self) -> None:
        try:
            if self._port_open or self._connected:
                self.controller.disconnect_device()
                return
            device = self.port_combo.currentText().strip()
            if not device:
                self._notice("Select or enter a serial port first.")
                self.port_combo.setFocus()
                return
            try:
                baudrate = int(self.baud_combo.currentText())
                if baudrate <= 0:
                    raise ValueError
            except ValueError:
                self._notice("Enter a positive, whole-number baud rate.")
                self.baud_combo.setFocus()
                return
            self.settings.device = device
            self.settings.baudrate = baudrate
            self._save_settings()
            self.controller.connect_device(device, baudrate)
        except Exception as exc:
            self._notice(f"Connection failed: {exc}")

    def _connection_changed(self, connected: bool, message: str) -> None:
        self._connected = connected
        self.statusBar().showMessage(message or ("Connected" if connected else "Disconnected"))
        self._refresh_queue_status()
        self._update_controls()

    def _connection_health_changed(self, state: str, description: str) -> None:
        self._connection_health = state
        self._port_open = state != "disconnected"
        self.connection_status.setToolTip(description)
        if state == "connected":
            self.connection_status.setText("● Connected")
            self.connection_status.setStyleSheet("color: #2e9d50;")
        elif state == "waiting":
            self.connection_status.setText("● Waiting for reply")
            self.connection_status.setStyleSheet("color: #c47f17;")
        else:
            self.connection_status.setText("● Disconnected")
            self.connection_status.setStyleSheet("")
            self.connection_status.setPalette(self.connection_status.parentWidget().palette())
        self._update_controls()

    def _send_commands(self) -> None:
        code = self.command_editor.toPlainText()
        revision = self.command_editor.edit_revision
        label = next((line.strip() for line in code.splitlines() if line.strip()), "")
        request_id = self._submit(code, label)
        if request_id:
            self._pending_manual[request_id] = (revision, code)

    def _submission_accepted(self, request_id: str) -> None:
        pending = self._pending_manual.pop(request_id, None)
        if pending is None:
            return
        revision, code = pending
        self.command_editor.remember_submission(code)
        if (self.command_editor.edit_revision == revision
                and self.command_editor.toPlainText() == code):
            self.command_editor.clear()

    def _submission_rejected(self, request_id: str, _error: str) -> None:
        self._pending_manual.pop(request_id, None)

    def _submit(self, code: str, label: str) -> str | None:
        if not self._connected:
            self._notice("Connect a serial device before enqueueing commands.")
            return
        if self._fault:
            self._notice(f"Reconnect before sending more commands. {self._fault}")
            return
        if not code.strip():
            self._notice("Enter at least one command.")
            return
        try:
            return self.controller.submit(code, label)
        except Exception as exc:
            self._notice(f"Could not enqueue commands: {exc}")

    def _toggle_pause(self) -> None:
        if self._fault:
            self._notice("Reconnect to recover from the connection fault.")
            return
        try:
            if self._paused:
                self.controller.resume()
            else:
                self.controller.pause()
        except Exception as exc:
            self._notice(f"Could not change queue state: {exc}")

    def _state_changed(self, paused: bool, fault: str) -> None:
        self._paused = paused
        self._fault = fault
        self._refresh_queue_status()
        if fault:
            self._notice(f"{fault} Reconnect to recover.")
        self._update_controls()

    def _refresh_queue_status(self) -> None:
        if self._fault:
            self.queue_status.setText("Fault · reconnect required")
        else:
            self.queue_status.setText("Paused" if self._paused else "Dispatch active" if self._connected else "Idle")

    def _queue_changed(self, blocks: object) -> None:
        selected = self._selected_batch()
        previous_ids = set(self._blocks)
        scroll = self.queue_table.verticalScrollBar()
        previous_scroll = scroll.value()
        self._blocks = {block.id: block for block in blocks}
        self.queue_table.blockSignals(True)
        self.queue_table.setCurrentCell(-1, -1)
        self.queue_table.clearSelection()
        self.queue_table.setRowCount(len(self._blocks))
        selected_row = None
        newest_item = None
        for row, block in enumerate(self._blocks.values()):
            errors = getattr(block, "errors", 0)
            status = block.status.replace("_", " ")
            values = [block.label, status, f"{block.completed} / {block.total}", str(block.remaining)]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                if errors:
                    item.setForeground(QBrush(QColor("#c23838")))
                    item.setToolTip(
                        f"{value}\n{errors} command error{'s' if errors != 1 else ''} reported in this batch."
                    )
                    if column == 1:
                        font = item.font()
                        font.setBold(True)
                        item.setFont(font)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, block.id)
                    if block.id not in previous_ids:
                        newest_item = item
                self.queue_table.setItem(row, column, item)
            if block.id == selected:
                selected_row = row
        if selected_row is not None:
            self.queue_table.selectRow(selected_row)
        self.queue_table.blockSignals(False)
        self.queue_table.doItemsLayout()
        if newest_item is not None:
            self.queue_table.scrollToItem(newest_item, QAbstractItemView.ScrollHint.PositionAtBottom)
        else:
            scroll.setValue(previous_scroll)
        self._update_controls()

    def _selected_batch(self) -> str | None:
        row = self.queue_table.currentRow()
        item = self.queue_table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _cancel_selected(self) -> None:
        batch_id = self._selected_batch()
        if batch_id:
            try:
                self.controller.cancel(batch_id)
            except Exception as exc:
                self._notice(f"Could not cancel batch: {exc}")

    def _update_controls(self) -> None:
        enabled = self._connected and not self._fault
        port_open = self._port_open or self._connected
        self.connect_button.setText("Disconnect" if port_open else "Connect")
        self.port_combo.setEnabled(not port_open)
        self.baud_combo.setEnabled(not port_open)
        self.send_button.setEnabled(bool(enabled))
        self.more_macros_button.setEnabled(bool(enabled))
        self.pause_button.setEnabled(bool(enabled))
        self.pause_button.setText("Resume" if self._paused else "Pause")
        selected = self._blocks.get(self._selected_batch())
        unsent = selected.remaining - int(selected.status == "running") if selected else 0
        self.cancel_button.setEnabled(unsent > 0)

    def _notice(self, message: str) -> None:
        self.notice_label.setText(message)
        self.notice_label.setVisible(bool(message))
        self.statusBar().showMessage(message, 15000)

    def _append_exchange(self, direction: str, text: str) -> None:
        timestamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        entry = TraceEntry(timestamp, direction, text)
        self.trace_entries.append(entry)
        self._append_trace_lines(
            (entry, line) for line in text.splitlines() or [""]
            if self._trace_line_visible(direction, line)
        )
        self._update_trace_count()

    def _trace_line_visible(self, direction: str, line: str) -> bool:
        return (self.show_wait_checkbox.isChecked() or direction != "RX"
                or line.strip().casefold() != "wait")

    def _rebuild_trace(self, _checked: bool = False) -> None:
        # Walk backward and stop at the view limit instead of rendering the full
        # session again. Filtering never changes raw entries or their timestamps.
        limit = self.trace.maximumBlockCount()
        recent = []
        for entry in reversed(self.trace_entries):
            for line in reversed(entry.text.splitlines() or [""]):
                if self._trace_line_visible(entry.direction, line):
                    recent.append((entry, line))
                    if limit and len(recent) >= limit:
                        break
            if limit and len(recent) >= limit:
                break
        self.trace.clear()
        self._append_trace_lines(reversed(recent))

    def _clear_trace(self) -> None:
        self.trace_entries.clear()
        self.trace.clear()
        self._update_trace_count()

    def _update_trace_count(self) -> None:
        count = len(self.trace_entries)
        self.trace_count.setText(f"{count:,} exchange{'s' if count != 1 else ''}")

    def _append_trace_lines(self, lines) -> None:
        scroll = self.trace.verticalScrollBar()
        follow = scroll.value() >= scroll.maximum() - 3
        cursor = self.trace.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        for entry, line in lines:
            direction = entry.direction
            lowered = line.strip().lower()
            color = QColor("#646e7c")
            if lowered.startswith(("error", "!!", "alarm")) or "error:" in lowered:
                color = QColor("#c23838")
            elif lowered == "ok" or lowered.startswith("ok "):
                color = QColor("#258450")
            elif lowered == "wait" or lowered.startswith("wait "):
                color = QColor("#7f8792")
            elif direction == "TX":
                color = QColor("#3876bb")
            elif direction == "RX":
                color = self.trace.palette().text().color()
            prefix_format = QTextCharFormat()
            prefix_format.setForeground(QColor("#7f8792"))
            if not self.trace.document().isEmpty():
                cursor.insertBlock()
            cursor.insertText(f"{entry.timestamp[11:23]}  {direction:4} ", prefix_format)
            line_format = QTextCharFormat()
            line_format.setForeground(color)
            cursor.insertText(line, line_format)
        if follow:
            scroll.setValue(scroll.maximum())

    def _save_trace(self) -> None:
        filename, _filter = QFileDialog.getSaveFileName(
            self, "Save complete serial trace",
            f"dexarm-trace-{datetime.now():%Y%m%d-%H%M%S}.txt", "Text files (*.txt);;All files (*)"
        )
        if not filename:
            return
        try:
            with Path(filename).open("w", encoding="utf-8", newline="") as handle:
                for entry in self.trace_entries:
                    handle.write(f"[{entry.timestamp}] {entry.direction} {entry.text}")
                    if not entry.text.endswith(("\n", "\r")):
                        handle.write("\n")
            self.statusBar().showMessage(f"Saved complete trace to {filename}", 10000)
        except OSError as exc:
            self._notice(f"Could not save trace: {exc}")

    def closeEvent(self, event) -> None:
        try:
            self.controller.shutdown()
        except Exception as exc:
            self._notice(f"Could not shut down serial worker: {exc}")
            event.ignore()
            return
        if not self._save_settings():
            QMessageBox.warning(self, "Settings not saved", self.notice_label.text())
        event.accept()
