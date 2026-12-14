"""Portable draft state and structured Qt controls for the layout manager.

Nothing in this module imports the Linux adapter or evaluates layout commands. The
tool-ring preview replays driver-shaped feedback through the shared overlay canvas.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import math
import re
import time

from PySide6.QtCore import QPointF, QRectF, QSize, QSocketNotifier, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListView, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from dialpad_capture import IDLE_STOP_SECONDS, MODIFIER_PAIRS, combination, convert, describe_keys
from dialpad_help import attach_help, help_button, show_context_help, with_help
from dialpad_i18n import overlay_labels, tr
from dialpad_icons import ICON_CHOICES
from dialpad_layout import SCHEMA_VERSIONS, dumps_layout, event_names, normalize_document, parse_json
from dialpad_overlay import BOX_HEIGHT, BOX_WIDTH, OverlayCanvas

DIRECTIONS = ("center", "clockwise", "counterclockwise")
# Locale keys for the geometry fields. Display sites must pass these values
# through tr(), so the geometry form in the manager shows the selected language.
GEOMETRY_LABELS = {
    "circle_center_x": "editor.geometry.circle_center_x",
    "circle_center_y": "editor.geometry.circle_center_y",
    "circle_diameter": "editor.geometry.circle_diameter",
    "center_button_diameter": "editor.geometry.center_button_diameter",
    "top_right_icon_width": "editor.geometry.top_right_icon_width",
    "top_right_icon_height": "editor.geometry.top_right_icon_height",
}


@dataclass
class DocumentDraft:
    """The last valid form and an unapplied raw draft are independent buffers."""

    document: dict
    revision: str | None = None
    baseline: str | None = None
    raw_text: str = ""
    raw_pending: bool = False

    @classmethod
    def opened(cls, layout, revision=None):
        serialized = dumps_layout(layout)
        return cls(deepcopy(layout.document), revision, serialized, serialized)

    @property
    def dirty(self):
        if self.raw_pending or self.baseline is None:
            return True
        try:
            return dumps_layout(normalize_document(self.document)) != self.baseline
        except ValueError:
            return True

    def edit_raw(self, text):
        self.raw_text = text
        self.raw_pending = text != self.form_json()

    def form_json(self):
        # Form controls can temporarily contain invalid geometry; raw editing is
        # still useful for correcting it, so do not validate just to display it.
        import json
        return json.dumps(self.document, ensure_ascii=False, indent=2) + "\n"

    def apply_raw(self):
        layout = parse_json(self.raw_text)
        self.document = deepcopy(layout.document)
        self.raw_pending = False
        return layout

    def discard_raw(self):
        self.raw_text = self.form_json()
        self.raw_pending = False

    def mark_saved(self, layout, revision):
        if self.raw_pending:
            raise ValueError(tr("editor.draft.apply_before_save"))
        self.document = deepcopy(layout.document)
        self.revision = revision
        self.baseline = dumps_layout(layout)
        self.raw_text = self.baseline


def rename_ordered(mapping, old, new):
    if new != old and new in mapping:
        raise ValueError(tr("editor.rename.already_exists", name=repr(new)))
    return {new if key == old else key: value for key, value in mapping.items()}


def move_ordered(mapping, name, offset, *, eligible=None):
    """Move only within a logical list, retaining unrelated fields in place."""
    keys = list(mapping)
    movable = [key for key in keys if eligible is None or eligible(key)]
    index = movable.index(name)
    target = index + offset
    if not 0 <= target < len(movable):
        return mapping
    other = movable[target]
    a, b = keys.index(name), keys.index(other)
    keys[a], keys[b] = keys[b], keys[a]
    return {key: mapping[key] for key in keys}


def action_items(target, direction):
    value = target.get(direction, [])
    return [value] if isinstance(value, dict) else value


def put_actions(target, direction, actions):
    """Retain the accepted singleton-object spelling until a list is needed."""
    if isinstance(target.get(direction), dict) and len(actions) == 1:
        target[direction] = actions[0]
    else:
        target[direction] = actions


def function_names(profile):
    return [key for key in profile if key not in DIRECTIONS]


def button(text, name, callback, parent=None):
    """Build a named push button from display text prepared by the caller."""
    result = QPushButton(text, parent)
    result.setObjectName(name)
    result.clicked.connect(callback)
    return result


class MetadataFields(QWidget):
    """Display metadata, including conditional icons, with lossless patching."""

    def __init__(self, original, parent=None, *, relative=False, command=False):
        super().__init__(parent)
        self.original = deepcopy(original)
        form = QFormLayout(self)
        self.fields = {}
        names = [("title", "editor.metadata.title"), ("icon", "editor.metadata.icon"),
                 ("unit", "editor.metadata.unit")]
        if command:
            names.insert(0, ("command", "editor.metadata.command"))
        names.append(("value", "editor.metadata.value"))
        for key, label in names:
            value = original.get(key, "")
            if key == "value" and not isinstance(value, str):
                value = ""
            edit = QLineEdit(value, self)
            edit.setObjectName("metadata_" + key)
            if key in ("command", "value"):
                edit.setPlaceholderText(tr("editor.metadata.driver_only_placeholder"))
            elif key == "icon":
                edit.setPlaceholderText(tr("editor.metadata.icon_placeholder"))
            self.fields[key] = edit
            if key == "icon":
                icon_row = QHBoxLayout()
                icon_row.addWidget(with_help(edit, key, self), 1)
                icon_row.addWidget(button(tr("editor.icons.choose"), "chooseIcon", self.choose_icon, self))
                form.addRow(tr(label), icon_row)
            else:
                form.addRow(tr(label), with_help(edit, key, self))
            if key == "icon":
                hint = QLabel(tr("editor.metadata.icon_hint"), self)
                hint.setObjectName("iconInputHint")
                hint.setWordWrap(True)
                attach_help(hint, "icon")
                form.addRow("", hint)
        self.fields["value"].setEnabled(not relative)
        if relative:
            self.fields["value"].setToolTip(tr("editor.metadata.relative_value_tooltip"))
        threshold_row = QHBoxLayout()
        self.threshold_enabled = QCheckBox(tr("editor.metadata.override"), self)
        self.threshold_enabled.setObjectName("thresholdEnabled")
        attach_help(self.threshold_enabled, "threshold")
        self.threshold_enabled.setChecked("treshold" in original)
        self.threshold = QDoubleSpinBox(self)
        self.threshold.setObjectName("thresholdValue")
        self.threshold.setDecimals(6)
        self.threshold.setRange(0.000001, 1e12)
        self.threshold.setSuffix(tr("editor.metadata.degrees_suffix"))
        self.threshold.setValue(original.get("treshold", 90))
        self.threshold.setEnabled(self.threshold_enabled.isChecked())
        self.threshold_enabled.toggled.connect(self.threshold.setEnabled)
        threshold_row.addWidget(self.threshold_enabled)
        threshold_row.addWidget(with_help(self.threshold, "threshold", self))
        form.addRow(tr("editor.metadata.threshold_row"), threshold_row)
        self.icons = QTableWidget(0, 2, self)
        self.icons.setObjectName("conditionalIcons")
        self.icons.setHorizontalHeaderLabels([tr("editor.metadata.query_result_column"),
                                              tr("editor.metadata.icon_column")])
        self.icons.horizontalHeader().setStretchLastSection(True)
        self.icons.setMinimumHeight(115)
        self.icons.setMaximumHeight(180)
        for key, value in original.get("icons", {}).items():
            self.add_icon(key, value)
        form.addRow(tr("editor.metadata.conditional_icons"), with_help(self.icons, "conditional_icons", self))
        controls = QHBoxLayout()
        controls.addWidget(button(tr("editor.metadata.add_icon"), "addConditionalIcon",
                                  lambda: self.add_icon("", "")))
        controls.addWidget(button(tr("editor.metadata.remove_icon"), "removeConditionalIcon", self.remove_icon))
        controls.addStretch()
        form.addRow(controls)
        self._initial_text = {key: edit.text() for key, edit in self.fields.items()}
        self._initial_threshold = self.threshold.value()
        self._initial_icons = self.icon_pairs()

    def choose_icon(self):
        dialog = IconPickerDialog(self.fields["icon"].text(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.fields["icon"].setText(dialog.value())

    def add_icon(self, key, value):
        row = self.icons.rowCount()
        self.icons.insertRow(row)
        self.icons.setItem(row, 0, QTableWidgetItem(key))
        self.icons.setItem(row, 1, QTableWidgetItem(value))

    def remove_icon(self):
        if self.icons.currentRow() >= 0:
            self.icons.removeRow(self.icons.currentRow())

    def icon_pairs(self):
        return [(self.icons.item(row, 0).text(), self.icons.item(row, 1).text())
                for row in range(self.icons.rowCount())]

    def patch(self, result):
        for key, edit in self.fields.items():
            if edit.isEnabled() and edit.text() != self._initial_text[key]:
                if edit.text():
                    result[key] = edit.text()
                else:
                    result.pop(key, None)
        enabled = self.threshold_enabled.isChecked()
        if enabled and ("treshold" not in self.original or self.threshold.value() != self._initial_threshold):
            result["treshold"] = self.threshold.value()
        elif not enabled:
            result.pop("treshold", None)
        pairs = self.icon_pairs()
        if pairs != self._initial_icons:
            if len({key for key, _ in pairs}) != len(pairs):
                raise ValueError(tr("editor.metadata.error.unique_icons"))
            result["icons"] = dict(pairs)
        return result


class IconPickerDialog(QDialog):
    """Themed symbolic icons, any theme icon name, or a local image file."""

    def __init__(self, current="", parent=None):
        super().__init__(parent)
        self.setObjectName("iconPicker")
        self.setWindowTitle(tr("editor.icons.title"))
        self.resize(560, 520)
        layout = QVBoxLayout(self)
        self.search = QLineEdit(self)
        self.search.setObjectName("iconSearch")
        self.search.setPlaceholderText(tr("editor.icons.search_placeholder"))
        layout.addWidget(self.search)
        self.icons = QListWidget(self)
        self.icons.setObjectName("iconChoices")
        self.icons.setViewMode(QListView.ViewMode.IconMode)
        self.icons.setIconSize(QSize(32, 32))
        self.icons.setGridSize(QSize(120, 72))
        self.icons.setResizeMode(QListView.ResizeMode.Adjust)
        self.icons.setWordWrap(True)
        for name in ICON_CHOICES:
            symbolic = name + "-symbolic"
            icon = QIcon.fromTheme(symbolic)
            item = QListWidgetItem(icon if not icon.isNull() else QIcon.fromTheme(name), name, self.icons)
            item.setData(Qt.ItemDataRole.UserRole, symbolic)
            item.setToolTip(symbolic)
        layout.addWidget(self.icons, 1)
        form = QFormLayout()
        self.name = QLineEdit(current, self)
        self.name.setObjectName("iconName")
        self.name.setPlaceholderText(tr("editor.metadata.icon_placeholder"))
        row = QHBoxLayout()
        row.addWidget(self.name, 1)
        row.addWidget(button(tr("editor.icons.file"), "chooseIconFile", self.choose_file, self))
        form.addRow(tr("editor.icons.name_label"), row)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.search.textChanged.connect(self.filter)
        self.icons.currentItemChanged.connect(
            lambda item, _previous: item is not None and self.name.setText(item.data(Qt.ItemDataRole.UserRole)))
        self.icons.itemDoubleClicked.connect(lambda _item: self.accept())

    def filter(self, text):
        text = text.casefold()
        for index in range(self.icons.count()):
            item = self.icons.item(index)
            item.setHidden(text not in item.text().casefold())

    def choose_file(self):
        path, _filter = QFileDialog.getOpenFileName(self, tr("editor.icons.file_title"), "",
                                                    tr("editor.icons.file_filter"))
        if path:
            self.name.setText(path)

    def value(self):
        return self.name.text().strip()


class KeyboardFeed:
    """A Linux ``KeyboardReader``'s events, delivered in the Qt event loop."""

    def __init__(self, reader, on_event, parent):
        self.reader = reader
        self.on_event = on_event
        self.error = ""
        self.notifiers = {}
        self.count = 0
        if reader is None:
            return
        try:
            self.count = reader.open()
        except (OSError, ImportError, RuntimeError) as exc:
            self.error = str(exc)
            return
        for fd in reader.fds():
            notifier = QSocketNotifier(fd, QSocketNotifier.Type.Read, parent)
            notifier.activated.connect(lambda *_args, fd=fd: self.readable(fd))
            self.notifiers[fd] = notifier

    def readable(self, fd):
        for event in self.reader.read(fd):
            self.on_event(*event)
        if fd not in self.reader.fds() and fd in self.notifiers:
            self.notifiers.pop(fd).setEnabled(False)

    def close(self):
        for notifier in self.notifiers.values():
            notifier.setEnabled(False)
        self.notifiers.clear()
        if self.reader is not None:
            self.reader.close()

    def unavailable_text(self):
        return tr("editor.capture.unavailable", error=self.error or tr("editor.capture.no_keyboard"))


class _KeyboardDialog(QDialog):
    """Keys are read from the keyboards, so they must never press its buttons."""

    def _button(self, text, name, callback):
        widget = button(text, name, callback, self)
        widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        widget.setAutoDefault(False)
        return widget

    def keyPressEvent(self, event):
        event.accept()

    def keyReleaseEvent(self, event):
        event.accept()

    def done(self, result):
        self.feed.close()
        super().done(result)


class KeyCaptureDialog(_KeyboardDialog):
    """Press a shortcut; the first complete one becomes the action's key list."""

    def __init__(self, reader, parent=None):
        super().__init__(parent)
        self.setObjectName("keyCapture")
        self.setWindowTitle(tr("editor.capture.title"))
        self.resize(460, 220)
        self.events = []
        self.keys = None
        layout = QVBoxLayout(self)
        self.note = QLabel(tr("editor.capture.instructions"), self)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.shown = QLabel("…", self)
        self.shown.setObjectName("capturedKeys")
        self.shown.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.shown.setStyleSheet("font-size: 18pt; padding: 12px;")
        self.shown.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.shown, 1)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self._button(tr("editor.capture.again"), "captureAgain", self.again))
        self.use = self._button(tr("editor.capture.use"), "useCapturedKeys", self.accept)
        self.use.setEnabled(False)
        row.addWidget(self.use)
        row.addWidget(self._button(tr("editor.capture.cancel"), "cancelCapture", self.reject))
        layout.addLayout(row)
        self.feed = KeyboardFeed(reader, self.on_event, self)
        if not self.feed.count:
            self.note.setText(self.feed.unavailable_text())

    def on_event(self, name, value, seconds):
        if self.keys is not None:
            return
        self.events.append((name, value, seconds))
        keys = combination(self.events)
        if keys:
            self.keys = keys
            self.shown.setText(describe_keys(keys) + "\n" + " + ".join(keys))
            self.use.setEnabled(True)

    def again(self):
        self.events = []
        self.keys = None
        self.shown.setText("…")
        self.use.setEnabled(False)


def describe_step(step):
    if "wait" in step:
        return tr("editor.steps.wait_item", seconds=step["wait"])
    if "command" in step:
        return tr("editor.steps.command_item", command=step["command"])
    return describe_keys(step.get("key"))


class MacroRecorderDialog(_KeyboardDialog):
    """Counts down, records the keyboards' keys (nothing is grabbed), then
    offers the steps; ``steps`` and ``replace`` hold the choice on accept."""

    COUNTDOWN = 3

    def __init__(self, reader, existing=0, parent=None):
        super().__init__(parent)
        self.setObjectName("macroRecorder")
        self.setWindowTitle(tr("editor.recorder.title"))
        self.resize(480, 520)
        self.existing = existing
        self.steps = []
        self.replace = True
        self.events = []
        self.last_key = 0.0
        self.remaining = self.COUNTDOWN
        layout = QVBoxLayout(self)
        self.big = QLabel(self)
        self.big.setObjectName("recorderState")
        self.big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.big.setStyleSheet("font-size: 20pt; padding: 8px;")
        layout.addWidget(self.big)
        self.note = QLabel(self)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.pauses = QCheckBox(tr("editor.recorder.keep_pauses"), self)
        self.pauses.setObjectName("keepPauses")
        self.pauses.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pauses.toggled.connect(self.refresh_steps)
        layout.addWidget(self.pauses)
        self.list = QListWidget(self)
        self.list.setObjectName("recordedSteps")
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addStretch()
        self.stop_button = self._button(tr("editor.recorder.stop"), "stopRecording", self.stop)
        self.again_button = self._button(tr("editor.recorder.again"), "recordAgain", self.again)
        self.append_button = self._button(tr("editor.recorder.append"), "appendRecording", lambda: self.finish(False))
        self.use_button = self._button(tr("editor.recorder.replace") if existing else tr("editor.recorder.use"),
                                       "useRecording", lambda: self.finish(True))
        for widget in (self.stop_button, self.again_button, self.append_button, self.use_button):
            row.addWidget(widget)
        row.addWidget(self._button(tr("editor.capture.cancel"), "cancelRecording", self.reject))
        layout.addLayout(row)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.tick)
        self.feed = KeyboardFeed(reader, self.on_event, self)
        self.state = "countdown" if self.feed.count else "unavailable"
        self._next_second = None
        if self.feed.count:
            self.timer.start()
        self.show_state()

    def show_state(self):
        recorded = self.recorded()
        if self.state == "unavailable":
            self.big.setText(tr("editor.recorder.unavailable_title"))
            self.note.setText(self.feed.unavailable_text())
        elif self.state == "countdown":
            self.big.setText(str(max(self.remaining, 1)))
            self.note.setText(tr("editor.recorder.countdown", seconds=max(self.remaining, 1)))
        elif self.state == "recording":
            self.big.setText(tr("editor.recorder.recording"))
            self.note.setText(tr("editor.recorder.recording_note", seconds=IDLE_STOP_SECONDS))
        else:
            self.big.setText(tr("editor.recorder.recorded") if recorded else tr("editor.recorder.nothing"))
            self.note.setText(tr("editor.recorder.review") if recorded else "")
        stopped = self.state == "stopped"
        self.stop_button.setVisible(self.state in ("countdown", "recording"))
        self.again_button.setVisible(stopped)
        self.append_button.setVisible(stopped and bool(recorded) and bool(self.existing))
        self.use_button.setVisible(stopped and bool(recorded))
        self.refresh_steps()

    def recorded(self):
        return convert(self.events, self.pauses.isChecked())

    def refresh_steps(self):
        self.list.clear()
        self.list.addItems([describe_step(step) for step in self.recorded()])
        self.list.scrollToBottom()

    def tick(self, now=None):
        now = time.monotonic() if now is None else now
        if self._next_second is None:
            self._next_second = now + 1
        if self.state == "countdown" and now >= self._next_second:
            self.remaining -= 1
            self._next_second += 1
            if self.remaining <= 0:
                self.events = []
                self.last_key = now
                self.state = "recording"
            self.show_state()
        elif self.state == "recording" and now - self.last_key >= IDLE_STOP_SECONDS:
            self.stop()

    def on_event(self, name, value, seconds):
        if self.state != "recording":
            return
        self.events.append((name, value, seconds))
        if value == 1:
            self.last_key = time.monotonic()
            self.refresh_steps()

    def stop(self):
        self.timer.stop()
        self.state = "stopped"
        self.show_state()

    def again(self):
        self.events = []
        self.remaining = self.COUNTDOWN
        self._next_second = None
        self.state = "countdown"
        self.timer.start()
        self.show_state()

    def finish(self, replace):
        self.steps = self.recorded()
        self.replace = replace
        self.accept()

    def done(self, result):
        self.timer.stop()
        super().done(result)


class FunctionDialog(QDialog):
    def __init__(self, name, original, parent=None, *, group=False):
        super().__init__(parent)
        self.setObjectName("functionDialog")
        self.setWindowTitle(tr("editor.function.title", name=name))
        self.resize(650, 480)
        self.original = deepcopy(original)
        self.result_value = None
        layout = QVBoxLayout(self)
        self.metadata = MetadataFields(original, self, command=not group)
        layout.addWidget(self.metadata)
        note = QLabel(tr("editor.function.group_note") if group else tr("editor.function.note"))
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.addButton(help_button("functions", self), QDialogButtonBox.ButtonRole.HelpRole)
        layout.addWidget(buttons)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_F1:
            show_context_help(self, "functions")
            event.accept()
            return
        super().keyPressEvent(event)

    def accept(self):
        try:
            self.result_value = self.metadata.patch(deepcopy(self.original))
        except ValueError as exc:
            QMessageBox.warning(self, tr("editor.function.invalid_metadata"), str(exc))
            return
        super().accept()


STEP_KINDS = ("key", "wait", "command")


def step_text(step):
    """A macro step as the steps table shows it: kind and editable value text."""
    if "wait" in step:
        return "wait", f"{step['wait']:g}"
    if "command" in step:
        return "command", step["command"]
    keys = step.get("key", [])
    keys = [keys] if isinstance(keys, str) else keys
    values = step.get("value")
    if isinstance(values, list):
        return "key", " + ".join(f"{key}:{value}" for key, value in zip(keys, values))
    return "key", " + ".join(keys)


def parse_step(kind, text):
    """The step for a table row; ValueError for text that cannot be one."""
    text = text.strip()
    if kind == "wait":
        return {"wait": float(text)}
    if kind == "command":
        if not text:
            raise ValueError(tr("editor.steps.error.empty_command"))
        return {"command": text}
    parts = [part.strip() for part in text.split("+") if part.strip()]
    if not parts:
        raise ValueError(tr("editor.steps.error.empty_keys"))
    if any(":" in part for part in parts):
        names, values = [], []
        for part in parts:
            name, _sep, value = part.partition(":")
            names.append(name.strip())
            values.append(int(value))
        return {"key": names, "value": values}
    return {"key": parts[0] if len(parts) == 1 else parts}


class ActionDialog(QDialog):
    """Edit all supported action kinds without inventing dummy key bindings.

    ``keyboard_reader`` makes a Linux ``KeyboardReader`` for key capture and
    macro recording; without it those buttons stay disabled.
    """

    def __init__(self, original=None, parent=None, *, keyboard_reader=None):
        super().__init__(parent)
        self.setObjectName("actionDialog")
        self.setWindowTitle(tr("editor.action.edit_title") if original is not None
                            else tr("editor.action.add_title"))
        self.resize(760, 860)
        self.original = deepcopy(original or {})
        self.keyboard_reader = keyboard_reader
        self.result_value = None
        layout = QVBoxLayout(self)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget(scroll)
        body = QVBoxLayout(content)
        form = QFormLayout()
        self.kind = QComboBox(self)
        self.kind.setObjectName("actionKind")
        for title, kind in [(tr("editor.action.kind.keys"), "keys"),
                            (tr("editor.action.kind.relative"), "relative"),
                            (tr("editor.action.kind.command"), "command"),
                            (tr("editor.action.kind.macro"), "macro"),
                            (tr("editor.action.kind.control"), "control")]:
            self.kind.addItem(title, kind)
        keys = self.original.get("key", [])
        if isinstance(keys, str):
            keys = [keys]
        if "steps" in self.original:
            current_kind = "macro"
        elif keys:
            current_kind = "relative" if keys[0].startswith("REL_") else "keys"
        else:
            current_kind = "command" if "command" in self.original else "control"
        self.kind.setCurrentIndex(self.kind.findData(current_kind))
        form.addRow(tr("editor.action.type_label"), with_help(self.kind, "action_type", self))
        self.modifier = QComboBox(self)
        self.modifier.setObjectName("actionModifier")
        self.modifier.setEditable(True)
        self.modifier.addItem("")
        self.modifier.addItems([name for name in event_names() if name.startswith("KEY_")])
        modifier = self.original.get("modifier", "")
        self._initial_modifier = " | ".join(modifier) if isinstance(modifier, list) else modifier
        self.modifier.setCurrentText(self._initial_modifier)
        self.modifier.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.modifier.setToolTip(tr("editor.action.modifier_tooltip"))
        modifier_row = QHBoxLayout()
        modifier_row.addWidget(with_help(self.modifier, "modifier", self), 1)
        for word, pair in MODIFIER_PAIRS.items():
            quick = button(word.capitalize(), "modifier_" + word,
                           lambda _checked=False, pair=pair: self.modifier.setCurrentText(" | ".join(pair)), self)
            quick.setToolTip(tr("editor.action.modifier_pair_tooltip", keys=" | ".join(pair)))
            modifier_row.addWidget(quick)
        form.addRow(tr("editor.action.modifier_label"), modifier_row)
        self.trigger = QComboBox(self)
        self.trigger.setObjectName("actionTrigger")
        # Display labels use explicit keys; the stored layout value stays canonical.
        self.trigger.addItem(tr("editor.action.trigger.release"), "release")
        self.trigger.addItem(tr("editor.action.trigger.immediate"), "immediate")
        self.trigger.setCurrentIndex(max(0, self.trigger.findData(self.original.get("trigger", "release"))))
        form.addRow(tr("editor.action.trigger_label"), with_help(self.trigger, "trigger", self))
        self.duration = QDoubleSpinBox(self)
        self.duration.setObjectName("actionDuration")
        self.duration.setRange(0, 1e12)
        self.duration.setDecimals(6)
        self.duration.setSuffix(tr("editor.action.duration_suffix"))
        self.duration.setValue(self.original.get("duration", 0))
        form.addRow(tr("editor.action.duration_label"), with_help(self.duration, "duration", self))
        self.command = QLineEdit(self.original.get("command", ""), self)
        self.command.setObjectName("actionCommand")
        self.command.setPlaceholderText(tr("editor.action.command_placeholder"))
        form.addRow(tr("editor.action.command_label"), with_help(self.command, "command", self))
        body.addLayout(form)
        self.event_group = QGroupBox(tr("editor.action.events_group"), self)
        event_layout = QHBoxLayout(self.event_group)
        catalog_column = QVBoxLayout()
        self.search = QLineEdit(self)
        self.search.setObjectName("eventSearch")
        self.search.setPlaceholderText(tr("editor.action.search_placeholder"))
        attach_help(self.search, "events")
        catalog_column.addWidget(self.search)
        self.catalog = QListWidget(self)
        self.catalog.setObjectName("eventCatalog")
        self.catalog.setMinimumHeight(140)
        catalog_column.addWidget(with_help(self.catalog, "events", self))
        catalog_column.addWidget(button(tr("editor.action.add_event"), "addEvent", self.add_selected_event))
        self.capture_button = button(tr("editor.action.capture"), "captureKeys", self.capture_keys)
        catalog_column.addWidget(self.capture_button)
        event_layout.addLayout(catalog_column, 1)
        selected_column = QVBoxLayout()
        self.events = QTableWidget(0, 2, self)
        self.events.setObjectName("selectedEvents")
        self.events.setHorizontalHeaderLabels([tr("editor.action.event_column"),
                                               tr("editor.action.value_column")])
        self.events.horizontalHeader().setStretchLastSection(True)
        self.events.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        selected_column.addWidget(with_help(self.events, "events", self))
        event_controls = QHBoxLayout()
        event_controls.addWidget(button(tr("editor.action.remove_event"), "removeEvent", self.remove_event))
        event_controls.addWidget(button(tr("editor.action.event_up"), "eventUp", lambda: self.move_event(-1)))
        event_controls.addWidget(button(tr("editor.action.event_down"), "eventDown", lambda: self.move_event(1)))
        selected_column.addLayout(event_controls)
        self.events_to_step = button(tr("editor.steps.add_events"), "addEventsStep", self.add_events_step)
        selected_column.addWidget(self.events_to_step)
        event_layout.addLayout(selected_column, 1)
        body.addWidget(self.event_group)
        values = self.original.get("value", [])
        if current_kind != "macro":
            for index, key in enumerate(keys):
                value = values[index] if isinstance(values, list) and index < len(values) else 1
                self.add_event(key, value)
        self.steps_group = QGroupBox(tr("editor.steps.group"), self)
        steps_layout = QVBoxLayout(self.steps_group)
        steps_note = QLabel(tr("editor.steps.note"), self)
        steps_note.setWordWrap(True)
        steps_layout.addWidget(steps_note)
        self.steps = QTableWidget(0, 2, self)
        self.steps.setObjectName("macroSteps")
        self.steps.setHorizontalHeaderLabels([tr("editor.steps.kind_column"), tr("editor.steps.value_column")])
        self.steps.horizontalHeader().setStretchLastSection(True)
        self.steps.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.steps.setMinimumHeight(150)
        steps_layout.addWidget(self.steps)
        step_controls = QHBoxLayout()
        step_controls.addWidget(button(tr("editor.steps.add_wait"), "addWaitStep",
                                       lambda: self.add_step({"wait": 0.2}, edited=True)))
        step_controls.addWidget(button(tr("editor.steps.add_command"), "addCommandStep",
                                       lambda: self.add_step({"command": ""}, edited=True)))
        step_controls.addWidget(button(tr("editor.steps.remove"), "removeStep", self.remove_step))
        step_controls.addWidget(button(tr("editor.steps.up"), "stepUp", lambda: self.move_step(-1)))
        step_controls.addWidget(button(tr("editor.steps.down"), "stepDown", lambda: self.move_step(1)))
        self.record_button = button(tr("editor.steps.record"), "recordMacro", self.record_macro)
        step_controls.addWidget(self.record_button)
        steps_layout.addLayout(step_controls)
        body.addWidget(self.steps_group)
        for step in self.original.get("steps", []) if isinstance(self.original.get("steps"), list) else []:
            self.add_step(step)
        self._steps_edited = False
        self.steps.itemChanged.connect(self._mark_steps_edited)
        for widget in (self.capture_button, self.record_button):
            widget.setEnabled(keyboard_reader is not None)
            if keyboard_reader is None:
                widget.setToolTip(tr("editor.capture.offline"))
        self.metadata = MetadataFields(self.original, self, relative=current_kind == "relative")
        metadata_box = QGroupBox(tr("editor.action.metadata_group"), self)
        QVBoxLayout(metadata_box).addWidget(self.metadata)
        body.addWidget(metadata_box)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        self.error = QLabel(self)
        self.error.setObjectName("actionError")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #c34735")
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.addButton(help_button("actions", self), QDialogButtonBox.ButtonRole.HelpRole)
        layout.addWidget(buttons)
        self.search.textChanged.connect(self.filter_events)
        self.catalog.itemDoubleClicked.connect(lambda _item: self.add_selected_event())
        self.kind.currentIndexChanged.connect(self.kind_changed)
        self._initial_kind = current_kind
        self._initial_events = self.event_pairs()
        self._initial_duration = self.duration.value()
        self.kind_changed()

    def filter_events(self):
        self.catalog.clear()
        prefix = "REL_" if self.kind.currentData() == "relative" else ("KEY_", "BTN_")
        if self.kind.currentData() == "macro":
            prefix = ("KEY_", "BTN_", "REL_")
        search = self.search.text().casefold()
        self.catalog.addItems([name for name in event_names() if name.startswith(prefix) and search in name.casefold()])

    def kind_changed(self):
        kind = self.kind.currentData()
        relative = kind == "relative"
        self.event_group.setEnabled(kind in ("keys", "relative", "macro"))
        self.events.setColumnHidden(1, not relative and kind != "macro")
        self.events_to_step.setVisible(kind == "macro")
        self.steps_group.setVisible(kind == "macro")
        self.command.setEnabled(kind not in ("control", "macro"))
        self.metadata.fields["value"].setEnabled(not relative)
        self.filter_events()

    def add_event(self, name, value=1):
        row = self.events.rowCount()
        self.events.insertRow(row)
        item = QTableWidgetItem(name)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.events.setItem(row, 0, item)
        numeric = QLineEdit(str(value), self.events)
        numeric.setObjectName("relativeEventValue")
        numeric.setToolTip(tr("editor.action.relative_value_tooltip"))
        # Signed REL_* values, not shell display queries: point at the events topic.
        attach_help(numeric, "events")
        self.events.setCellWidget(row, 1, numeric)
        self.events.selectRow(row)

    def add_selected_event(self):
        item = self.catalog.currentItem()
        if item:
            self.add_event(item.text())

    def remove_event(self):
        if self.events.currentRow() >= 0:
            self.events.removeRow(self.events.currentRow())

    def event_pairs(self):
        return [(self.events.item(row, 0).text(), int(self.events.cellWidget(row, 1).text()))
                for row in range(self.events.rowCount())]

    def set_events(self, names):
        self.events.setRowCount(0)
        for name in names:
            self.add_event(name)

    def move_event(self, offset):
        index = self.events.currentRow()
        try:
            pairs = self.event_pairs()
        except ValueError:
            self.error.setText(tr("editor.action.error.signed_integers"))
            return
        if index < 0 or not 0 <= index + offset < len(pairs):
            return
        pairs[index], pairs[index + offset] = pairs[index + offset], pairs[index]
        self.events.setRowCount(0)
        for name, value in pairs:
            self.add_event(name, value)
        self.events.selectRow(index + offset)

    def capture_keys(self):
        if self.keyboard_reader is None:
            return
        dialog = KeyCaptureDialog(self.keyboard_reader(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.keys:
            return
        if self.kind.currentData() not in ("keys", "macro"):
            self.kind.setCurrentIndex(self.kind.findData("keys"))
        self.set_events(dialog.keys)

    # --- macro steps ---------------------------------------------------------------

    def _mark_steps_edited(self, *unused):
        self._steps_edited = True

    def add_step(self, step, *, edited=False):
        kind, text = step_text(step)
        row = self.steps.rowCount()
        self.steps.blockSignals(True)
        self.steps.insertRow(row)
        selector = QComboBox(self.steps)
        selector.setObjectName("stepKind")
        for name in STEP_KINDS:
            selector.addItem(tr(f"editor.steps.kind.{name}"), name)
        selector.setCurrentIndex(selector.findData(kind))
        selector.currentIndexChanged.connect(self._mark_steps_edited)
        self.steps.setCellWidget(row, 0, selector)
        self.steps.setItem(row, 1, QTableWidgetItem(text))
        self.steps.blockSignals(False)
        self.steps.selectRow(row)
        if edited:
            self._steps_edited = True

    def step_rows(self):
        return [(self.steps.cellWidget(row, 0).currentData(), self.steps.item(row, 1).text())
                for row in range(self.steps.rowCount())]

    def set_step_rows(self, rows):
        self.steps.setRowCount(0)
        for kind, text in rows:
            self.add_step({"command": text})
            row = self.steps.rowCount() - 1
            self.steps.cellWidget(row, 0).setCurrentIndex(STEP_KINDS.index(kind))
        self._steps_edited = True

    def step_values(self):
        result = []
        for index, (kind, text) in enumerate(self.step_rows()):
            try:
                result.append(parse_step(kind, text))
            except ValueError as exc:
                raise ValueError(tr("editor.steps.error.row", row=index + 1, detail=exc)) from exc
        return result

    def remove_step(self):
        if self.steps.currentRow() >= 0:
            self.steps.removeRow(self.steps.currentRow())
            self._steps_edited = True

    def move_step(self, offset):
        index = self.steps.currentRow()
        rows = self.step_rows()
        if index < 0 or not 0 <= index + offset < len(rows):
            return
        rows[index], rows[index + offset] = rows[index + offset], rows[index]
        self.set_step_rows(rows)
        self.steps.selectRow(index + offset)

    def add_events_step(self):
        try:
            pairs = self.event_pairs()
        except ValueError:
            self.error.setText(tr("editor.action.error.signed_integers"))
            return
        if not pairs:
            self.error.setText(tr("editor.action.error.no_events"))
            return
        names = [name for name, _value in pairs]
        if any(name.startswith("REL_") for name in names):
            step = {"key": names, "value": [value for _name, value in pairs]}
        else:
            step = {"key": names[0] if len(names) == 1 else names}
        self.add_step(step, edited=True)
        self.events.setRowCount(0)
        self.error.clear()

    def record_macro(self):
        if self.keyboard_reader is None:
            return
        dialog = MacroRecorderDialog(self.keyboard_reader(), self.steps.rowCount(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.steps:
            return
        rows = [] if dialog.replace else self.step_rows()
        self.set_step_rows(rows + [step_text(step) for step in dialog.steps])

    def accept(self):
        try:
            result = deepcopy(self.original)
            kind = self.kind.currentData()
            pairs = self.event_pairs() if kind != "macro" else []
            if kind in ("keys", "relative"):
                keys = [key for key, _value in pairs]
                if not keys:
                    raise ValueError(tr("editor.action.error.no_events"))
                if kind == "relative" and any(not key.startswith("REL_") for key in keys):
                    raise ValueError(tr("editor.action.error.remove_keyboard"))
                if kind == "keys" and any(key.startswith("REL_") for key in keys):
                    raise ValueError(tr("editor.action.error.remove_relative"))
                if pairs != self._initial_events or kind != self._initial_kind:
                    result["key"] = keys[0] if len(keys) == 1 and not isinstance(self.original.get("key"), list) else keys
                if kind == "relative":
                    result["value"] = [value for _key, value in pairs]
                elif isinstance(result.get("value"), list):
                    result.pop("value")
            else:
                result.pop("key", None)
                if isinstance(result.get("value"), list):
                    result.pop("value")
            if kind == "macro":
                if self._steps_edited or self._initial_kind != "macro":
                    result["steps"] = self.step_values()
                if not result.get("steps"):
                    raise ValueError(tr("editor.steps.error.none"))
            else:
                result.pop("steps", None)
            command = self.command.text() if kind not in ("control", "macro") else ""
            command_changed = command != self.original.get("command", "") or kind != self._initial_kind
            if command_changed:
                if command:
                    result["command"] = command
                else:
                    result.pop("command", None)
            if kind == "command" and not command and (command_changed or "command" not in self.original):
                raise ValueError(tr("editor.action.error.command_required"))
            modifier = self.modifier.currentText().strip()
            if modifier != self._initial_modifier.strip():
                names = [name for name in re.split(r"[|,\s]+", modifier) if name]
                if not names:
                    result.pop("modifier", None)
                else:
                    result["modifier"] = names[0] if len(names) == 1 else names
            if self.trigger.currentData() != self.original.get("trigger", "release"):
                result["trigger"] = self.trigger.currentData()
            if self.duration.value() != self._initial_duration:
                result["duration"] = self.duration.value()
            self.result_value = self.metadata.patch(result)
            # Validate in a minimal complete document using the same validator; its
            # original message is retained as the appended detail.
            try:
                normalize_document({"schema_version": SCHEMA_VERSIONS[-1], "geometry": {
                    "circle_center_x": 100, "circle_center_y": 100, "circle_diameter": 100,
                    "center_button_diameter": 40, "top_right_icon_width": 20, "top_right_icon_height": 20,
                }, "app_shortcuts": {"none": {"center": [self.result_value]}}})
            except ValueError as exc:
                raise ValueError(tr("editor.action.error.invalid", detail=exc)) from exc
        except (ValueError, TypeError) as exc:
            self.error.setText(str(exc))
            return
        super().accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_F1:
            show_context_help(self, "actions")
            event.accept()
            return
        super().keyPressEvent(event)


class GeometryCanvas(QWidget):
    geometryChanged = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("geometryCanvas")
        self.setMinimumSize(360, 300)
        self.geometry_data = {}
        self.device_bounds = None
        self._drag = None
        self._drag_bounds = None
        self.setToolTip(tr("editor.geometry.canvas_tooltip"))
        attach_help(self, "geometry")

    def set_geometry(self, geometry):
        self.geometry_data = dict(geometry)
        self.update()

    def set_device_bounds(self, bounds):
        self.device_bounds = dict(bounds) if bounds else None
        self.update()

    def bounds(self):
        if self._drag_bounds:
            return self._drag_bounds
        if self.device_bounds:
            b = self.device_bounds
            return b["min_x"], b["min_y"], b["max_x"], b["max_y"]
        g = self.geometry_data
        radius = max(1, g.get("circle_diameter", 100)) / 2
        x, y = g.get("circle_center_x", 100), g.get("circle_center_y", 100)
        return (min(0, x - radius * 1.3), min(0, y - radius * 1.3),
                max(x + radius * 1.5, g.get("top_right_icon_width", 20) * 2),
                max(y + radius * 1.5, g.get("top_right_icon_height", 20) * 2))

    def transform(self):
        x0, y0, x1, y1 = self.bounds()
        scale = min((self.width() - 48) / max(1, x1 - x0), (self.height() - 72) / max(1, y1 - y0))
        origin = QPointF((self.width() - (x1 - x0) * scale) / 2,
                         42 + (self.height() - 66 - (y1 - y0) * scale) / 2)
        return origin, scale

    def point(self, x, y):
        origin, scale = self.transform()
        x0, y0, _x1, _y1 = self.bounds()
        return origin + QPointF((x - x0) * scale, (y - y0) * scale)

    def handles(self):
        g = self.geometry_data
        x, y = g["circle_center_x"], g["circle_center_y"]
        _x0, y0, x1, _y1 = self.bounds()
        return {"outer": self.point(x + g["circle_diameter"] / 2, y),
                "inner": self.point(x, y + g["center_button_diameter"] / 2),
                "activation": self.point(x1 - g["top_right_icon_width"], y0 + g["top_right_icon_height"])}

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), self.palette().base())
        painter.setPen(self.palette().text().color())
        label = (tr("editor.geometry.measured_bounds") if self.device_bounds
                 else tr("editor.geometry.schematic"))
        painter.drawText(QRectF(8, 4, self.width() - 16, 30), Qt.AlignmentFlag.AlignCenter, label)
        if not self.geometry_data:
            return
        g = self.geometry_data
        x0, y0, x1, y1 = self.bounds()
        rect = QRectF(self.point(x0, y0), self.point(x1, y1))
        painter.setPen(QPen(QColor("#8b99a7"), 1.5))
        painter.setBrush(QColor("#eaf0f5"))
        painter.drawRoundedRect(rect, 8, 8)
        activation = QRectF(self.point(x1 - g["top_right_icon_width"], y0),
                            self.point(x1, y0 + g["top_right_icon_height"]))
        painter.setBrush(QColor("#e8ad5577"))
        painter.setPen(QPen(QColor("#ad7924"), 2))
        painter.drawRect(activation)
        painter.drawText(activation, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                         tr("editor.geometry.activation_region"))
        center = self.point(g["circle_center_x"], g["circle_center_y"])
        _origin, scale = self.transform()
        painter.setPen(QPen(QColor("#3d78b1"), 2))
        painter.setBrush(QColor("#6ca5d655"))
        r = g["circle_diameter"] * scale / 2
        painter.drawEllipse(center, r, r)
        painter.setBrush(QColor("#6ca5d699"))
        r = g["center_button_diameter"] * scale / 2
        painter.drawEllipse(center, r, r)
        painter.drawText(QRectF(center.x() - 60, center.y() - 12, 120, 24), Qt.AlignmentFlag.AlignCenter,
                         tr("editor.geometry.drag_to_move"))
        painter.setBrush(QColor("#ffffff"))
        for point in self.handles().values():
            painter.drawRect(QRectF(point.x() - 5, point.y() - 5, 10, 10))

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self.geometry_data:
            return
        point = event.position()
        for name, handle in self.handles().items():
            if (point - handle).manhattanLength() <= 18:
                self._drag = (name, point, dict(self.geometry_data))
                break
        if self._drag is None:
            g = self.geometry_data
            center = self.point(g["circle_center_x"], g["circle_center_y"])
            _origin, scale = self.transform()
            if math.hypot(point.x() - center.x(), point.y() - center.y()) <= g["circle_diameter"] * scale / 2:
                self._drag = ("move", point, dict(g))
        if self._drag:
            self._drag_bounds = self.bounds()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if not self._drag:
            return
        name, start, original = self._drag
        _origin, scale = self.transform()
        delta = (event.position() - start) / scale
        g = dict(original)
        if name == "move":
            g["circle_center_x"] = round(original["circle_center_x"] + delta.x(), 3)
            g["circle_center_y"] = round(original["circle_center_y"] + delta.y(), 3)
        elif name == "outer":
            g["circle_diameter"] = round(max(original["center_button_diameter"], original["circle_diameter"] + delta.x() * 2, 1), 3)
        elif name == "inner":
            g["center_button_diameter"] = round(min(original["circle_diameter"], max(1, original["center_button_diameter"] + delta.y() * 2)), 3)
        else:
            g["top_right_icon_width"] = round(max(1, original["top_right_icon_width"] - delta.x()), 3)
            g["top_right_icon_height"] = round(max(1, original["top_right_icon_height"] + delta.y()), 3)
        self.geometry_data = g
        self.geometryChanged.emit(g)
        self.update()

    def mouseReleaseEvent(self, event):
        self._drag = None
        self._drag_bounds = None
        self.unsetCursor()
        self.update()


class RingPreview(QWidget):
    """Static tool-ring appearance drawn by the same canvas as the live overlay.

    The preview replays one complete feedback payload rebuilt from the stored
    document, so it shows the live rendering without a socket or any execution.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("functionRingPreview")
        self.names = []
        self.titles = []
        self.icons = []
        self.minimum = 4
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.caption = QLabel(tr("editor.preview.caption", width=BOX_WIDTH, height=BOX_HEIGHT), self)
        self.caption.setObjectName("ringPreviewCaption")
        self.caption.setWordWrap(True)
        caption_row = QHBoxLayout()
        caption_row.addWidget(self.caption, 1)
        caption_row.addWidget(help_button("functions", self))
        layout.addLayout(caption_row)
        self.canvas = OverlayCanvas(self, background=QColor("#30343b"))
        self.canvas.labels = overlay_labels()
        attach_help(self.canvas, "functions")
        layout.addWidget(self.canvas, 0, Qt.AlignmentFlag.AlignHCenter)
        self.note = QLabel(self)
        self.note.setObjectName("ringPreviewNote")
        self.note.setWordWrap(True)
        attach_help(self.note, "functions")
        layout.addWidget(self.note)
        layout.addStretch(1)
        self.set_profile({})


    def set_profile(self, profile, minimum=4):
        self.names = function_names(profile)
        self.titles = [profile[name].get("title", name) for name in self.names]
        self.icons = [profile[name].get("icon") for name in self.names]
        self.minimum = max(1, minimum)
        slices = max(len(self.names), self.minimum)
        padding = slices - len(self.names)
        # The driver's own keys: titles in stored order clockwise from the top,
        # base icons only, and None for every unnamed padding slice.
        self.canvas.set_feedback({
            "titles": self.titles + [None] * padding,
            "icons": self.icons + [None] * padding,
            "title": None,
            "selected_index": None,
            "value": None,
            "unit": None,
            "value_angle_start": None,
            "value_show_only_progress": True,
            "input": None,
            "enabled": True,
        })
        if self.names:
            order = tr("editor.preview.order_named",
                       count=len(self.names), slices=slices, padding=padding, minimum=self.minimum)
        else:
            order = tr("editor.preview.order_single")
        self.note.setText(order + "\n" + tr("editor.preview.static_note"))
