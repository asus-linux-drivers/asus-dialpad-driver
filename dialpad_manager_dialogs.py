"""Optional PySide6 dialogs of the layout manager beyond the layout form.

Ready functions and application packs, installed applications, AI import,
window-title contexts, the first-run setup wizard, the skin editor and guided
calibration. Nothing here runs a layout command; dialogs that change the
driver's configuration or talk to it get the Linux adapter from the manager.
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import re

from PySide6.QtCore import QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QImageReader, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QVBoxLayout,
    QWizard, QWizardPage,
)

from dialpad_i18n import overlay_labels, tr
from dialpad_icons import icon_for_title
from dialpad_layout import normalize_document
from dialpad_layout_editor import button
from dialpad_overlay import BOX_HEIGHT, BOX_WIDTH, DIAL_SCALE, OverlayCanvas
from dialpad_painter import OUTER_R
from dialpad_presets import (
    ai_prompt, extract_json, library_entries, library_function,
    pack_entries, pack_profile, required_schema_version, shell_commands,
)
from dialpad_skins import (
    COLOR_KEYS, DIAL_SHAPES, DIR_KEY, MENU_STYLES, OUTLINE_BOX, OUTLINE_POINTS_MAX, OUTLINE_POINTS_MIN,
    OUTLINE_PRESETS, OUTLINE_RADIUS_MIN, TILE_SHAPES, TILE_SIZE_MAX, TILE_SIZE_MIN, color_to_hex,
    delete_unused_picture, delete_user_skin, drag_outline, is_builtin, load_skins, new_skin_id,
    outline_limit, resample_outline, resolve_skin, save_user_skin, skin_name, skins_dir,
    without_private_keys,
)

OVERLAY_POSITIONS = ("center", "top", "bottom")
SAMPLE_TITLES = ("Volume", "Scroll", "Zoom", "Tabs", "Undo / Redo")
# Imported background pictures are scaled so their shorter side is at most this.
BACKGROUND_SIZE = 720


def confirm_commands(parent, document):
    """The trust gate before a layout is activated: list every shell command, default Cancel."""
    fields = shell_commands(document)
    if not fields:
        return True
    box = QMessageBox(QMessageBox.Icon.Warning, tr("manager.trust.confirm_title"), tr("manager.trust.confirm_body"),
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, parent)
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.setDetailedText("\n\n".join(f"{path}\n{command}" for path, command in fields))
    return box.exec() == QMessageBox.StandardButton.Yes


def import_background(config_dir, path):
    """Store a picture of any readable format as a PNG in the skins folder; returns its name."""
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString())
    shorter = min(image.width(), image.height())
    if shorter > BACKGROUND_SIZE:
        image = image.scaled(round(image.width() * BACKGROUND_SIZE / shorter),
                             round(image.height() * BACKGROUND_SIZE / shorter),
                             Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    directory = skins_dir(config_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stem = new_skin_id(Path(path).stem, {item.stem for item in directory.glob("*.png")})
    if not image.save(str(directory / f"{stem}.png"), "PNG"):
        raise OSError(f"Cannot write {directory / f'{stem}.png'}")
    return f"{stem}.png"


def preset_text(key, default):
    """``dialpad_presets`` titles in the manager's language."""
    return tr(key)


def _snake(name):
    return re.sub(r"[A-Z]", lambda match: "_" + match.group().lower(), name)


def _ok_cancel(dialog, layout, ok_text=None):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    if ok_text:
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return buttons


def _theme_icon(name):
    if name and Path(name).is_absolute():
        return QIcon(name)
    return QIcon.fromTheme(name or "")


class PresetDialog(QDialog):
    """Choose one ready function or application pack, previewing its exact JSON."""

    def __init__(self, title, entries, preview, parent=None, *, ok_text=None):
        """``entries``: (id, label, section label or None, icon); ``preview(id)`` → JSON data."""
        super().__init__(parent)
        self.setObjectName("presetDialog")
        self.setWindowTitle(title)
        self.resize(820, 560)
        self.preview = preview
        layout = QVBoxLayout(self)
        self.search = QLineEdit(self)
        self.search.setObjectName("presetSearch")
        self.search.setPlaceholderText(tr("manager.presets.search_placeholder"))
        layout.addWidget(self.search)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        self.list = QListWidget(split)
        self.list.setObjectName("presetList")
        self.list.setIconSize(QSize(20, 20))
        section = None
        for identifier, label, heading, icon in entries:
            if heading is not None and heading != section:
                section = heading
                header = QListWidgetItem(heading, self.list)
                header.setFlags(Qt.ItemFlag.NoItemFlags)
                font = header.font()
                font.setBold(True)
                header.setFont(font)
            item = QListWidgetItem(_theme_icon(icon), label, self.list)
            item.setData(Qt.ItemDataRole.UserRole, identifier)
        self.json = QPlainTextEdit(split)
        self.json.setObjectName("presetPreview")
        self.json.setReadOnly(True)
        self.json.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        split.setSizes([300, 520])
        layout.addWidget(split, 1)
        note = QLabel(tr("manager.presets.preview_note"), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        self.buttons = _ok_cancel(self, layout, ok_text)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.list.currentItemChanged.connect(self._selected)
        self.list.itemDoubleClicked.connect(lambda item: self.selected() and self.accept())
        self.search.textChanged.connect(self._filter)

    def _filter(self, text):
        text = text.casefold()
        for index in range(self.list.count()):
            item = self.list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) is not None:
                item.setHidden(text not in item.text().casefold())

    def _selected(self, item, _previous=None):
        identifier = item.data(Qt.ItemDataRole.UserRole) if item else None
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(identifier is not None)
        self.json.setPlainText(json.dumps(self.preview(identifier), ensure_ascii=False, indent=2)
                               if identifier is not None else "")

    def selected(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None


def function_library_dialog(parent=None):
    """Library entries come in category order."""
    entries = []
    for identifier, category in library_entries():
        title, function = library_function(identifier, preset_text)
        entries.append((identifier, title, tr(f"presets.categories.{category}"), function.get("icon")))
    return PresetDialog(tr("manager.presets.library_title"), entries,
                        lambda identifier: library_function(identifier, preset_text)[1], parent,
                        ok_text=tr("manager.presets.add"))


def pack_dialog(parent=None):
    entries = [(identifier, tr("manager.presets.pack_item", name=name, rule=rule), None, None)
               for identifier, name, rule in pack_entries()]
    return PresetDialog(tr("manager.presets.packs_title"), entries,
                        lambda identifier: dict([pack_profile(identifier)]), parent,
                        ok_text=tr("manager.presets.apply_pack"))


class AppPickerDialog(QDialog):
    """Installed desktop applications; the rule is editable before it is added."""

    def __init__(self, applications, parent=None):
        super().__init__(parent)
        self.setObjectName("appPicker")
        self.setWindowTitle(tr("manager.apps.title"))
        self.resize(560, 600)
        layout = QVBoxLayout(self)
        note = QLabel(tr("manager.apps.note"), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        self.search = QLineEdit(self)
        self.search.setObjectName("appSearch")
        self.search.setPlaceholderText(tr("manager.apps.search_placeholder"))
        layout.addWidget(self.search)
        self.list = QListWidget(self)
        self.list.setObjectName("installedApplications")
        self.list.setIconSize(QSize(24, 24))
        for application in applications:
            item = QListWidgetItem(_theme_icon(application["icon"]),
                                   tr("manager.apps.item", name=application["name"], rule=application["rule"]),
                                   self.list)
            item.setData(Qt.ItemDataRole.UserRole, application["rule"])
        if not applications:
            QListWidgetItem(tr("manager.apps.none_found"), self.list).setFlags(Qt.ItemFlag.NoItemFlags)
        layout.addWidget(self.list, 1)
        form = QFormLayout()
        self.rule = QLineEdit(self)
        self.rule.setObjectName("applicationRule")
        form.addRow(tr("manager.apps.rule_label"), self.rule)
        layout.addLayout(form)
        self.buttons = _ok_cancel(self, layout, tr("manager.apps.add"))
        self.search.textChanged.connect(self._filter)
        self.list.currentItemChanged.connect(
            lambda item, _previous: item is not None and item.data(Qt.ItemDataRole.UserRole)
            and self.rule.setText(item.data(Qt.ItemDataRole.UserRole)))
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())

    def _filter(self, text):
        text = text.casefold()
        for index in range(self.list.count()):
            item = self.list.item(index)
            item.setHidden(text not in item.text().casefold())

    def value(self):
        return self.rule.text().strip().lower()


class ContextDialog(QDialog):
    """A window-title context: a name and the title text that selects it."""

    def __init__(self, name="", title="", parent=None):
        super().__init__(parent)
        self.setObjectName("contextDialog")
        self.setWindowTitle(tr("manager.contexts.dialog_title"))
        layout = QVBoxLayout(self)
        note = QLabel(tr("manager.contexts.dialog_note"), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.name = QLineEdit(name, self)
        self.name.setObjectName("contextName")
        self.title = QLineEdit(title, self)
        self.title.setObjectName("contextTitle")
        self.title.setPlaceholderText(tr("manager.contexts.title_placeholder"))
        form.addRow(tr("manager.contexts.name_label"), self.name)
        form.addRow(tr("manager.contexts.title_label"), self.title)
        layout.addLayout(form)
        _ok_cancel(self, layout)

    def accept(self):
        if not any(part.strip() for part in self.title.text().split("|")):
            QMessageBox.warning(self, tr("manager.contexts.dialog_title"), tr("manager.contexts.title_required"))
            return
        super().accept()

    def value(self):
        return self.name.text().strip(), self.title.text().strip()


class AiImportDialog(QDialog):
    """Ask an AI assistant to edit the layout, then review its reply before use.

    Every shell command of the reply is listed and must be acknowledged; the
    layout's measured geometry is always kept.
    """

    def __init__(self, document, parent=None):
        super().__init__(parent)
        self.setObjectName("aiImport")
        self.setWindowTitle(tr("manager.ai.title"))
        self.resize(900, 760)
        self.original = deepcopy(document)
        self.document = None
        layout = QVBoxLayout(self)
        intro = QLabel(tr("manager.ai.intro"), self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        request_row = QHBoxLayout()
        self.request = QLineEdit(self)
        self.request.setObjectName("aiRequest")
        self.request.setPlaceholderText(tr("manager.ai.request_placeholder"))
        request_row.addWidget(self.request, 1)
        request_row.addWidget(button(tr("manager.ai.copy_prompt"), "copyAiPrompt", self.copy_prompt, self))
        layout.addLayout(request_row)
        layout.addWidget(QLabel(tr("manager.ai.reply_label"), self))
        self.reply = QPlainTextEdit(self)
        self.reply.setObjectName("aiReply")
        self.reply.setPlaceholderText(tr("manager.ai.reply_placeholder"))
        layout.addWidget(self.reply, 2)
        layout.addWidget(button(tr("manager.ai.check"), "checkAiReply", self.check, self))
        self.summary = QLabel(self)
        self.summary.setObjectName("aiSummary")
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.summary)
        self.commands = QListWidget(self)
        self.commands.setObjectName("aiCommands")
        layout.addWidget(self.commands, 1)
        self.trust = QCheckBox(tr("manager.ai.trust"), self)
        self.trust.setObjectName("aiTrustCommands")
        self.trust.toggled.connect(self._update)
        layout.addWidget(self.trust)
        self.buttons = _ok_cancel(self, layout, tr("manager.ai.import"))
        self.reply.textChanged.connect(self._invalidate)
        self._invalidate()

    def prompt(self):
        return ai_prompt(self.original, self.request.text().strip())

    def copy_prompt(self):
        QGuiApplication.clipboard().setText(self.prompt())
        self.summary.setText(tr("manager.ai.copied"))

    def _invalidate(self):
        self.document = None
        self.commands.clear()
        self.trust.setChecked(False)
        self.trust.setEnabled(False)
        self._update()

    def _update(self, *unused):
        ready = self.document is not None and (self.commands.count() == 0 or self.trust.isChecked())
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ready)

    def check(self):
        self._invalidate()
        try:
            candidate = extract_json(self.reply.toPlainText())
            kept_geometry = candidate.get("geometry") != self.original.get("geometry")
            candidate["geometry"] = deepcopy(self.original["geometry"])
            if not isinstance(candidate.get("schema_version"), int):
                candidate["schema_version"] = required_schema_version(candidate)
            normalize_document(candidate)
        except (ValueError, TypeError, AttributeError) as exc:
            self.summary.setText(tr("manager.ai.invalid", error=str(exc)))
            self.summary.setStyleSheet("color: #c34735")
            return False
        self.summary.setStyleSheet("")
        commands = shell_commands(candidate)
        for path, command in commands:
            item = QListWidgetItem(f"{command}\n    {path}", self.commands)
            item.setToolTip(path)
        text = tr("manager.ai.valid", rules=len(candidate["app_shortcuts"]), commands=len(commands))
        if kept_geometry:
            text += "\n" + tr("manager.ai.geometry_kept")
        self.summary.setText(text)
        self.document = candidate
        self.trust.setEnabled(bool(commands))
        self._update()
        return True


def sample_feedback(skin_payload=None):
    """A ring like a real one, for appearance previews."""
    payload = {
        "titles": list(SAMPLE_TITLES), "icons": [icon_for_title(title) for title in SAMPLE_TITLES],
        "title": SAMPLE_TITLES[1], "selected_index": 1, "value": None, "unit": None,
        "value_angle_start": None, "value_show_only_progress": True, "input": None, "enabled": True,
    }
    if skin_payload is not None:
        payload["appearance"] = {"skin": skin_payload}
    return payload


def preview_canvas(parent):
    canvas = OverlayCanvas(parent, background=QColor("#30343b"))
    canvas.labels = overlay_labels()
    canvas.set_feedback(sample_feedback())
    return canvas


class OutlineCanvas(OverlayCanvas):
    """The skin preview; while ``editing``, its custom outline's points are handles.

    Points sit at equal angles clockwise from the top and move only along
    their spokes (``drag_outline``), so every shape stays around the centre.
    """

    outlineChanged = Signal(list)
    HANDLE_R = 6
    GRAB_DISTANCE = 14

    def __init__(self, parent=None):
        super().__init__(parent, background=QColor("#30343b"))
        self.labels = overlay_labels()
        self.set_feedback(sample_feedback())
        self.points = []
        self.editing = False
        self.mirror = True
        self._dragging = None

    def frame(self):
        """Centre and full outline radius of the dial in widget pixels."""
        return BOX_WIDTH / 2, BOX_HEIGHT / 2, OUTER_R * DIAL_SCALE

    def spoke(self, index):
        """Unit direction of a point's spoke, clockwise from the top."""
        angle = index / len(self.points) * 2 * math.pi - math.pi / 2
        return math.cos(angle), math.sin(angle)

    def handle(self, index):
        cx, cy, radius = self.frame()
        dx, dy = self.spoke(index)
        return QPointF(cx + radius * self.points[index] * dx, cy + radius * self.points[index] * dy)

    def nearest(self, position):
        best, best_distance = None, self.GRAB_DISTANCE
        for index in range(len(self.points)):
            distance = (self.handle(index) - position).manhattanLength()
            if distance <= best_distance:
                best, best_distance = index, distance
        return best

    def drag_to(self, index, position):
        """Move one handle to the projection of ``position`` on its spoke."""
        cx, cy, radius = self.frame()
        dx, dy = self.spoke(index)
        along = (position.x() - cx) * dx + (position.y() - cy) * dy
        points = drag_outline(self.points, index, along / radius, self.mirror)
        if points != self.points:
            self.points = points
            self.outlineChanged.emit(list(points))
            self.update()

    def mousePressEvent(self, event):
        self._dragging = self.nearest(event.position()) if self.editing else None

    def mouseMoveEvent(self, event):
        if self._dragging is not None:
            self.drag_to(self._dragging, event.position())

    def mouseReleaseEvent(self, event):
        self._dragging = None

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.editing or not self.points:
            return
        cx, cy, radius = self.frame()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(128, 166, 255, 90), 1))
        ring = OUTLINE_RADIUS_MIN
        while ring <= 1.0001:
            painter.drawEllipse(QPointF(cx, cy), radius * ring, radius * ring)
            ring += 0.1
        count = len(self.points)
        for index in range(count):
            dx, dy = self.spoke(index)
            inner, reach = radius * OUTLINE_RADIUS_MIN, radius * outline_limit(index, count)
            painter.drawLine(QPointF(cx + dx * inner, cy + dy * inner), QPointF(cx + dx * reach, cy + dy * reach))
        dashed = QPen(QColor(128, 166, 255, 90), 1, Qt.PenStyle.DashLine)
        painter.setPen(dashed)
        box = radius * OUTLINE_BOX
        painter.drawRect(int(cx - box), int(cy - box), int(2 * box), int(2 * box))
        painter.setPen(QPen(QColor("white"), 2))
        painter.setBrush(QColor(54, 133, 227))
        for index in range(count):
            size = self.HANDLE_R + (2 if index == self._dragging else 0)
            painter.drawEllipse(self.handle(index), size, size)
        painter.end()


class SkinEditorDialog(QDialog):
    """Edit user skins, preview them, and choose the overlay's skin, position and scale.

    Built-in skins are read-only: duplicate one to change it. Saving writes
    ``<config>/skins/<id>.json`` (and imported pictures next to it); "Use"
    patches ``dialpad_dev`` through the adapter, and the driver reloads both.
    """

    def __init__(self, config_dir, adapter, configuration, parent=None):
        super().__init__(parent)
        self.setObjectName("skinEditor")
        self.setWindowTitle(tr("manager.skins.title"))
        self.resize(1100, 760)
        self.config_dir = Path(config_dir)
        self.adapter = adapter
        self.skins = load_skins(self.config_dir)
        self.current = configuration.get("main", "skin", fallback="").strip()
        self.edited = None
        self.outline = None
        self.background = None
        self.created_pictures = []
        self._loading = False
        layout = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget(self)
        self.list.setObjectName("skinList")
        left.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addWidget(button(tr("manager.skins.duplicate"), "duplicateSkin", self.duplicate, self))
        self.delete_button = button(tr("manager.skins.delete"), "deleteSkin", self.delete, self)
        row.addWidget(self.delete_button)
        left.addLayout(row)
        layout.addLayout(left, 1)
        middle = QVBoxLayout()
        self.readonly_note = QLabel(tr("manager.skins.builtin_note"), self)
        self.readonly_note.setWordWrap(True)
        middle.addWidget(self.readonly_note)
        form = QFormLayout()
        self.name = QLineEdit(self)
        self.name.setObjectName("skinName")
        self.name.textEdited.connect(self._changed)
        form.addRow(tr("manager.skins.name"), self.name)
        self.menu = self._choices("skinMenu", "menu", MENU_STYLES)
        form.addRow(tr("manager.skins.menu_label"), self.menu)
        self.shape = self._choices("skinShape", "shape", DIAL_SHAPES)
        form.addRow(tr("manager.skins.shape_label"), self.shape)
        self.tile = self._choices("skinTile", "tile", TILE_SHAPES)
        form.addRow(tr("manager.skins.tile_label"), self.tile)
        self.tile_size = QDoubleSpinBox(self)
        self.tile_size.setObjectName("skinTileSize")
        self.tile_size.setRange(TILE_SIZE_MIN, TILE_SIZE_MAX)
        self.tile_size.setSingleStep(0.05)
        self.tile_size.valueChanged.connect(self._changed)
        form.addRow(tr("manager.skins.tile_size"), self.tile_size)
        self.shadow = QDoubleSpinBox(self)
        self.shadow.setObjectName("skinShadow")
        self.shadow.setRange(0, 1)
        self.shadow.setSingleStep(0.05)
        self.shadow.valueChanged.connect(self._changed)
        form.addRow(tr("manager.skins.shadow"), self.shadow)
        middle.addLayout(form)
        self.background_group = QGroupBox(tr("manager.skins.background_group"), self)
        background_form = QFormLayout(self.background_group)
        picture_row = QHBoxLayout()
        self.picture = QLabel(self)
        self.picture.setObjectName("backgroundPicture")
        picture_row.addWidget(self.picture, 1)
        self.choose_picture_button = button(tr("manager.skins.background_choose"), "chooseBackground",
                                            self.choose_picture, self)
        self.remove_picture_button = button(tr("manager.skins.background_remove"), "removeBackground",
                                            self.remove_picture, self)
        picture_row.addWidget(self.choose_picture_button)
        picture_row.addWidget(self.remove_picture_button)
        background_form.addRow(tr("manager.skins.background_picture"), picture_row)
        self.opacity = QDoubleSpinBox(self)
        self.opacity.setObjectName("backgroundOpacity")
        self.opacity.setRange(0.05, 1)
        self.opacity.setSingleStep(0.05)
        self.opacity.setValue(0.6)
        self.opacity.valueChanged.connect(self._opacity_changed)
        background_form.addRow(tr("manager.skins.background_opacity"), self.opacity)
        middle.addWidget(self.background_group)
        colors = QGroupBox(tr("manager.skins.colors"), self)
        grid = QGridLayout(colors)
        self.color_buttons = {}
        for index, key in enumerate(("accent", *COLOR_KEYS)):
            widget = QPushButton(self)
            widget.setObjectName("skinColor_" + key)
            widget.clicked.connect(lambda _checked=False, key=key: self.pick_color(key))
            self.color_buttons[key] = widget
            grid.addWidget(QLabel(tr(f"manager.skins.palette.{_snake(key)}"), self), index // 2, (index % 2) * 2)
            grid.addWidget(widget, index // 2, (index % 2) * 2 + 1)
        middle.addWidget(colors)
        middle.addStretch()
        layout.addLayout(middle, 2)
        right = QVBoxLayout()
        self.canvas = OutlineCanvas(self)
        self.canvas.setObjectName("skinPreview")
        self.canvas.outlineChanged.connect(self._outline_dragged)
        right.addWidget(self.canvas, 0, Qt.AlignmentFlag.AlignHCenter)
        self.outline_group = QGroupBox(tr("manager.skins.outline_group"), self)
        outline_layout = QVBoxLayout(self.outline_group)
        outline_note = QLabel(tr("manager.skins.outline_note"), self)
        outline_note.setWordWrap(True)
        outline_layout.addWidget(outline_note)
        presets = QHBoxLayout()
        for preset, points, smooth in OUTLINE_PRESETS:
            presets.addWidget(button(tr(f"manager.skins.outline_presets.{preset}"), "outlinePreset_" + preset,
                                     lambda _checked=False, points=points, smooth=smooth:
                                     self.use_outline({"points": list(points), "smooth": smooth}), self))
        outline_layout.addLayout(presets)
        options = QHBoxLayout()
        options.addWidget(QLabel(tr("manager.skins.outline_points"), self))
        self.point_count = QSpinBox(self)
        self.point_count.setObjectName("outlinePoints")
        self.point_count.setRange(OUTLINE_POINTS_MIN, OUTLINE_POINTS_MAX)
        self.point_count.valueChanged.connect(self._point_count_changed)
        options.addWidget(self.point_count)
        self.smooth = QCheckBox(tr("manager.skins.outline_smooth"), self)
        self.smooth.setObjectName("outlineSmooth")
        self.smooth.toggled.connect(self._smooth_changed)
        options.addWidget(self.smooth)
        self.mirror = QCheckBox(tr("manager.skins.outline_mirror"), self)
        self.mirror.setObjectName("outlineMirror")
        self.mirror.setChecked(True)
        self.mirror.toggled.connect(lambda checked: setattr(self.canvas, "mirror", checked))
        options.addWidget(self.mirror)
        options.addStretch()
        outline_layout.addLayout(options)
        right.addWidget(self.outline_group)
        overlay = QGroupBox(tr("manager.skins.overlay_group"), self)
        overlay_form = QFormLayout(overlay)
        self.position = QComboBox(self)
        self.position.setObjectName("overlayPosition")
        for position in OVERLAY_POSITIONS:
            self.position.addItem(tr(f"manager.skins.positions.{position}"), position)
        self.position.setCurrentIndex(max(0, self.position.findData(
            configuration.get("main", "overlay_position", fallback="center").strip())))
        overlay_form.addRow(tr("manager.skins.position"), self.position)
        self.scale = QDoubleSpinBox(self)
        self.scale.setObjectName("overlayScale")
        self.scale.setRange(0.25, 3)
        self.scale.setSingleStep(0.05)
        try:
            self.scale.setValue(float(configuration.get("main", "overlay_scale", fallback="0.75")))
        except ValueError:
            self.scale.setValue(0.75)
        overlay_form.addRow(tr("manager.skins.scale"), self.scale)
        right.addWidget(overlay)
        self.status = QLabel(self)
        self.status.setObjectName("skinStatus")
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        right.addStretch()
        row = QHBoxLayout()
        self.save_button = button(tr("manager.skins.save"), "saveSkin", self.save, self)
        row.addWidget(self.save_button)
        self.use_button = button(tr("manager.skins.use"), "useSkin", self.use, self)
        self.use_button.setEnabled(adapter is not None)
        row.addWidget(self.use_button)
        row.addWidget(button(tr("manager.skins.close"), "closeSkins", self.reject, self))
        right.addLayout(row)
        layout.addLayout(right, 2)
        self.list.currentItemChanged.connect(self._selected)
        self._fill(self.current if self.current in self.skins else None)

    def _choices(self, name, kind, values):
        widget = QComboBox(self)
        widget.setObjectName(name)
        for value in values:
            widget.addItem(tr(f"manager.skins.{kind}.{value}"), value)
        widget.currentIndexChanged.connect(self._changed)
        return widget

    def _fill(self, selected=None):
        self._loading = True
        self.list.clear()
        for skin_id in self.skins:
            label = skin_name(self.skins, skin_id)
            if is_builtin(skin_id):
                label = tr("manager.skins.builtin_item", name=label)
            if skin_id == self.current:
                label = tr("manager.skins.current_item", name=label)
            item = QListWidgetItem(label, self.list)
            item.setData(Qt.ItemDataRole.UserRole, skin_id)
        self._loading = False
        ids = list(self.skins)
        if ids:
            self.list.setCurrentRow(ids.index(selected) if selected in ids else 0)

    def skin_id(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def editable(self):
        return self.skin_id() is not None and not is_builtin(self.skin_id())

    def _selected(self, *unused):
        if self._loading or self.skin_id() is None:
            return
        skin_id = self.skin_id()
        resolved = resolve_skin(self.skins, skin_id)
        self.edited = {**without_private_keys(self.skins[skin_id])}
        self.outline = resolved["outline"]
        background = self.edited.get("background")
        self.background = dict(background) if isinstance(background, dict) else None
        self._loading = True
        self.name.setText(skin_name(self.skins, skin_id))
        for widget, key in ((self.menu, "menu"), (self.tile, "tile")):
            widget.setCurrentIndex(max(0, widget.findData(resolved[key])))
        shape = self.edited.get("shape") if self.edited.get("shape") in DIAL_SHAPES else resolved["shape"]
        self.shape.setCurrentIndex(max(0, self.shape.findData(shape)))
        self.tile_size.setValue(resolved["tileSize"])
        self.shadow.setValue(resolved["palette"]["shadow"])
        if self.background:
            self.opacity.setValue(float(self.background.get("opacity", 1)))
        self.colors = {"accent": resolved["accent"],
                       **{key: resolved["palette"][key] for key in COLOR_KEYS}}
        self._loading = False
        editable = self.editable()
        for widget in (self.name, self.menu, self.shape, self.tile, self.tile_size, self.shadow,
                       self.background_group, self.outline_group, *self.color_buttons.values()):
            widget.setEnabled(editable)
        self.readonly_note.setVisible(not editable)
        self.delete_button.setEnabled(editable)
        self.save_button.setEnabled(editable)
        self._show_colors()
        self._changed()

    def _show_colors(self):
        for key, widget in self.color_buttons.items():
            hex_color = color_to_hex(self.colors[key])
            widget.setText(hex_color)
            red, green, blue, _alpha = self.colors[key]
            text = "#000000" if red * 0.3 + green * 0.59 + blue * 0.11 > 0.55 else "#ffffff"
            widget.setStyleSheet(f"background-color: {hex_color[:7]}; color: {text};")

    def skin_data(self):
        """The edited skin as it is saved: the source's other fields are kept."""
        skin = dict(self.edited or {})
        skin.pop("base", None)
        skin.update({
            "name": self.name.text().strip() or tr("manager.skins.unnamed"),
            "menu": self.menu.currentData(), "shape": self.shape.currentData(), "tile": self.tile.currentData(),
            "tileSize": round(self.tile_size.value(), 3), "accent": color_to_hex(self.colors["accent"]),
            "palette": {**{key: color_to_hex(self.colors[key]) for key in COLOR_KEYS},
                        "shadow": round(self.shadow.value(), 3)},
        })
        if self.outline:
            skin["outline"] = {"points": list(self.outline["points"]), "smooth": self.outline["smooth"]}
        if self.background:
            skin["background"] = dict(self.background)
        else:
            skin.pop("background", None)
        return skin

    def _changed(self, *unused):
        if self._loading or self.skin_id() is None:
            return
        custom = self.shape.currentData() == "custom"
        if custom and not self.outline:
            _preset, points, smooth = OUTLINE_PRESETS[1]
            self.outline = {"points": list(points), "smooth": smooth}
        self.outline_group.setVisible(custom)
        bubbles = self.menu.currentData() == "bubbles"
        self.tile.setEnabled(self.editable() and bubbles)
        self.tile_size.setEnabled(self.editable() and bubbles)
        self.picture.setText(self.background["image"] if self.background else tr("manager.skins.background_none"))
        self.remove_picture_button.setEnabled(bool(self.background))
        self.opacity.setEnabled(bool(self.background))
        if self.outline:
            self._loading = True
            self.point_count.setValue(len(self.outline["points"]))
            self.smooth.setChecked(self.outline["smooth"])
            self._loading = False
            self.canvas.points = list(self.outline["points"])
        self.canvas.editing = custom and self.editable()
        skin = {**self.skin_data(), DIR_KEY: str(skins_dir(self.config_dir))}
        self.canvas.skin = resolve_skin({**self.skins, "__preview": skin}, "__preview")
        self.canvas.update()

    def use_outline(self, outline):
        self.outline = outline
        self._changed()

    def _outline_dragged(self, points):
        self.use_outline({"points": points, "smooth": self.smooth.isChecked()})

    def _point_count_changed(self, count):
        if not self._loading and self.outline and count != len(self.outline["points"]):
            self.use_outline({"points": resample_outline(self.outline["points"], count),
                              "smooth": self.outline["smooth"]})

    def _smooth_changed(self, smooth):
        if not self._loading and self.outline:
            self.use_outline({"points": self.outline["points"], "smooth": smooth})

    def _opacity_changed(self, value):
        if not self._loading and self.background:
            self.background["opacity"] = round(value, 2)
            self._changed()

    def set_picture(self, path):
        """Import a picture as the edited skin's background."""
        try:
            image = import_background(self.config_dir, path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr("manager.skins.background_failed"), str(exc))
            return False
        self.created_pictures.append(image)
        self.background = {"image": image, "opacity": round(self.opacity.value(), 2)}
        self._changed()
        return True

    def choose_picture(self):
        path, _filter = QFileDialog.getOpenFileName(self, tr("manager.skins.background_title"), "",
                                                    tr("manager.skins.background_filter"))
        if path:
            self.set_picture(path)

    def remove_picture(self):
        self.background = None
        self._changed()

    def pick_color(self, key):
        red, green, blue, alpha = self.colors[key]
        chosen = QColorDialog.getColor(QColor.fromRgbF(red, green, blue, alpha), self,
                                       tr("manager.skins.pick_color"),
                                       QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if chosen.isValid():
            self.colors[key] = (chosen.redF(), chosen.greenF(), chosen.blueF(), chosen.alphaF())
            self._show_colors()
            self._changed()

    def duplicate(self):
        source = self.skin_id()
        if source is None:
            return
        name = tr("manager.skins.copy_name", name=skin_name(self.skins, source))
        skin_id = new_skin_id(name, self.skins)
        resolved = resolve_skin(self.skins, source)
        skin = {key: value for key, value in without_private_keys(self.skins[source]).items()
                if key not in ("base", "name", "description")}
        skin.update({"name": name, "accent": color_to_hex(resolved["accent"]),
                     "palette": {**{key: color_to_hex(resolved["palette"][key]) for key in COLOR_KEYS},
                                 "shadow": resolved["palette"]["shadow"]},
                     "menu": resolved["menu"], "shape": resolved["shape"], "tile": resolved["tile"],
                     "tileSize": resolved["tileSize"]})
        if resolved["outline"]:
            skin["outline"] = resolved["outline"]
        if not self._write(skin_id, skin):
            return
        self._fill(skin_id)

    def _write(self, skin_id, skin):
        try:
            save_user_skin(self.config_dir, skin_id, skin)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr("manager.skins.save_failed"), str(exc))
            return False
        self.skins = load_skins(self.config_dir)
        self.status.setText(tr("manager.skins.saved", name=skin.get("name", skin_id)))
        return True

    def save(self):
        if not self.editable():
            return False
        skin_id = self.skin_id()
        previous = (self.skins[skin_id].get("background") or {}).get("image")
        if not self._write(skin_id, self.skin_data()):
            return False
        delete_unused_picture(self.config_dir, previous)
        self._fill(skin_id)
        return True

    def delete(self):
        if not self.editable():
            return
        skin_id = self.skin_id()
        if skin_id == self.current:
            QMessageBox.warning(self, tr("manager.skins.delete"), tr("manager.skins.delete_current"))
            return
        if QMessageBox.question(self, tr("manager.skins.delete"),
                                tr("manager.skins.delete_body", name=skin_name(self.skins, skin_id))
                                ) != QMessageBox.StandardButton.Yes:
            return
        picture = (self.skins[skin_id].get("background") or {}).get("image")
        try:
            delete_user_skin(self.config_dir, skin_id)
            delete_unused_picture(self.config_dir, picture)
        except OSError as exc:
            QMessageBox.warning(self, tr("manager.skins.delete"), str(exc))
            return
        self.skins = load_skins(self.config_dir)
        self._fill(self.current)

    def use(self):
        skin_id = self.skin_id()
        if skin_id is None or self.adapter is None:
            return
        if not is_builtin(skin_id) and not self.save():
            return
        try:
            self.adapter.update_config(self.config_dir, {
                "skin": skin_id, "overlay_position": self.position.currentData(),
                "overlay_scale": round(self.scale.value(), 3)})
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr("manager.skins.use_failed"), str(exc))
            return
        self.current = skin_id
        self._fill(skin_id)
        self.status.setText(tr("manager.skins.used", name=skin_name(self.skins, skin_id)))

    def done(self, result):
        """Pictures imported in this session that no saved skin uses are removed."""
        for picture in self.created_pictures:
            delete_unused_picture(self.config_dir, picture)
        self.created_pictures = []
        super().done(result)


class SetupWizard(QWizard):
    """First run: choose the layout for this laptop and the overlay's look."""

    def __init__(self, config_dir, install_dir, adapter, sources, configuration, parent=None):
        super().__init__(parent)
        self.setObjectName("setupWizard")
        self.setWindowTitle(tr("manager.wizard.title"))
        self.resize(760, 620)
        self.config_dir = Path(config_dir)
        self.install_dir = Path(install_dir)
        self.adapter = adapter
        try:
            suggestion = adapter.read_layout_suggestion(install_dir)
        except OSError:
            suggestion = None
        configured = configuration.get("main", "layout", fallback="").strip()
        identifiers = [source.identifier for source in sources]

        page = QWizardPage(self)
        page.setTitle(tr("manager.wizard.welcome_title"))
        layout = QVBoxLayout(page)
        text = QLabel(tr("manager.wizard.welcome_body"), page)
        text.setWordWrap(True)
        layout.addWidget(text)
        self.addPage(page)

        page = QWizardPage(self)
        page.setTitle(tr("manager.wizard.layout_title"))
        page.setSubTitle(tr("manager.wizard.layout_subtitle"))
        layout = QVBoxLayout(page)
        self.layouts = QListWidget(page)
        self.layouts.setObjectName("wizardLayouts")
        for source in sources:
            label = source.identifier
            if source.identifier == suggestion:
                label = tr("manager.wizard.suggested_item", identifier=label)
            item = QListWidgetItem(label, self.layouts)
            item.setData(Qt.ItemDataRole.UserRole, source.identifier)
        initial = configured if configured in identifiers else suggestion if suggestion in identifiers else None
        if initial:
            self.layouts.setCurrentRow(identifiers.index(initial))
        elif identifiers:
            self.layouts.setCurrentRow(0)
        layout.addWidget(self.layouts, 1)
        hint = QLabel(tr("manager.wizard.suggestion", identifier=suggestion) if suggestion
                      else tr("manager.wizard.no_suggestion"), page)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.addPage(page)

        page = QWizardPage(self)
        page.setTitle(tr("manager.wizard.appearance_title"))
        page.setSubTitle(tr("manager.wizard.appearance_subtitle"))
        layout = QHBoxLayout(page)
        form = QFormLayout()
        self.skins = load_skins(self.config_dir)
        self.skin = QComboBox(page)
        self.skin.setObjectName("wizardSkin")
        for skin_id in self.skins:
            self.skin.addItem(skin_name(self.skins, skin_id), skin_id)
        current_skin = configuration.get("main", "skin", fallback="").strip()
        self.skin.setCurrentIndex(max(0, self.skin.findData(current_skin)))
        form.addRow(tr("manager.skins.skin_label"), self.skin)
        self.position = QComboBox(page)
        self.position.setObjectName("wizardPosition")
        for position in OVERLAY_POSITIONS:
            self.position.addItem(tr(f"manager.skins.positions.{position}"), position)
        self.position.setCurrentIndex(max(0, self.position.findData(
            configuration.get("main", "overlay_position", fallback="center").strip())))
        form.addRow(tr("manager.skins.position"), self.position)
        self.scale = QDoubleSpinBox(page)
        self.scale.setObjectName("wizardScale")
        self.scale.setRange(0.25, 3)
        self.scale.setSingleStep(0.05)
        try:
            self.scale.setValue(float(configuration.get("main", "overlay_scale", fallback="0.75")))
        except ValueError:
            self.scale.setValue(0.75)
        form.addRow(tr("manager.skins.scale"), self.scale)
        layout.addLayout(form, 1)
        self.canvas = preview_canvas(page)
        layout.addWidget(self.canvas)
        self.skin.currentIndexChanged.connect(self._preview)
        self._preview()
        self.addPage(page)

        page = QWizardPage(self)
        page.setTitle(tr("manager.wizard.finish_title"))
        layout = QVBoxLayout(page)
        text = QLabel(tr("manager.wizard.finish_body"), page)
        text.setWordWrap(True)
        layout.addWidget(text)
        self.addPage(page)

    def _preview(self, *unused):
        self.canvas.skin = resolve_skin(self.skins, self.skin.currentData())
        self.canvas.update()

    def selected_layout(self):
        item = self.layouts.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def apply(self, expected_revision=None):
        """Request the chosen layout and write the appearance; raises on failure."""
        layout = self.selected_layout()
        if not layout:
            raise ValueError(tr("manager.wizard.no_layout"))
        self.adapter.activate_layout(self.config_dir, layout, self.install_dir, expected_revision=expected_revision)
        self.adapter.update_config(self.config_dir, {
            "skin": self.skin.currentData(), "overlay_position": self.position.currentData(),
            "overlay_scale": round(self.scale.value(), 3)})

    def accept(self):
        """Like the manager's activation: the layout's shell commands are shown first."""
        try:
            if not self.selected_layout():
                raise ValueError(tr("manager.wizard.no_layout"))
            loaded = self.adapter.load_layout(self.selected_layout(), self.config_dir, self.install_dir)
            if not confirm_commands(self, loaded.layout.document):
                return
            self.apply(loaded.revision)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr("manager.wizard.failed"), str(exc))
            return
        super().accept()


CALIBRATION_MESSAGES = ("trace_ring", "trace_center", "finished", "cancelled")
CALIBRATION_ERRORS = ("too_short", "partial", "not_round", "not_center", "timeout")


class CalibrationDialog(QDialog):
    """Guide the driver's calibration and save its measured geometry.

    The driver measures (``control calibrate-start``); this dialog only shows
    the status endpoint's stable codes and saves a finished result.
    """

    def __init__(self, config_dir, install_dir, adapter, parent=None, *, poll_interval=250):
        super().__init__(parent)
        self.setObjectName("calibrationDialog")
        self.setWindowTitle(tr("manager.calibration.title"))
        self.resize(560, 420)
        self.config_dir = config_dir
        self.install_dir = install_dir
        self.adapter = adapter
        self.status = None
        self.started = False
        layout = QVBoxLayout(self)
        intro = QLabel(tr("manager.calibration.intro"), self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.step = QLabel(self)
        self.step.setObjectName("calibrationStep")
        self.step.setWordWrap(True)
        self.step.setStyleSheet("font-size: 14pt; padding: 8px;")
        layout.addWidget(self.step, 1)
        self.detail = QLabel(self)
        self.detail.setObjectName("calibrationDetail")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.detail)
        row = QHBoxLayout()
        self.start_button = button(tr("manager.calibration.start"), "startCalibration", self.start, self)
        self.cancel_button = button(tr("manager.calibration.cancel"), "cancelCalibration", self.cancel, self)
        self.save_button = button(tr("manager.calibration.save"), "saveCalibration", self.save, self)
        for widget in (self.start_button, self.cancel_button, self.save_button):
            row.addWidget(widget)
        row.addStretch()
        row.addWidget(button(tr("manager.calibration.close"), "closeCalibration", self.reject, self))
        layout.addLayout(row)
        self.timer = QTimer(self)
        self.timer.setInterval(poll_interval)
        self.timer.timeout.connect(self.poll)
        self.poll()
        self.timer.start()

    def calibration(self):
        return (self.status or {}).get("calibration") or {}

    def poll(self):
        try:
            self.status = self.adapter.get_status(self.config_dir, timeout=0.12)
            error = ""
        except (OSError, RuntimeError, ValueError) as exc:
            self.status = None
            error = str(exc)
        self.show_state(error)

    def show_state(self, error=""):
        state = self.calibration()
        active = bool(state.get("active"))
        result = state.get("result")
        message = state.get("message")
        if self.status is None:
            self.step.setText(tr("manager.calibration.unavailable", error=error))
        elif not self.started and not active:
            self.step.setText(tr("manager.calibration.ready"))
        elif message in CALIBRATION_MESSAGES:
            text = tr(f"manager.calibration.messages.{message}")
            if active:
                text = tr("manager.calibration.step", index=state.get("step_index", 0) + 1,
                          total=state.get("steps", 2), text=text)
            self.step.setText(text)
        details = []
        if state.get("error") in CALIBRATION_ERRORS:
            details.append(tr(f"manager.calibration.errors.{state['error']}"))
        if active:
            details.append(tr("manager.calibration.points", count=state.get("points", 0)))
        if result:
            details.append(tr("manager.calibration.result", **result))
        self.detail.setText("\n".join(details))
        self.start_button.setEnabled(self.status is not None and not active)
        self.cancel_button.setEnabled(active)
        self.save_button.setEnabled(bool(result) and bool((self.status or {}).get("applied")))

    def start(self):
        try:
            self.adapter.send_control(self.config_dir, "calibrate-start")
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, tr("manager.calibration.title"), str(exc))
            return
        self.started = True
        self.poll()

    def cancel(self):
        try:
            self.adapter.send_control(self.config_dir, "calibrate-cancel")
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, tr("manager.calibration.title"), str(exc))
        self.poll()

    def save(self):
        result = self.calibration().get("result")
        applied = (self.status or {}).get("applied") or {}
        if not result or not applied.get("identifier"):
            return
        try:
            loaded = self.adapter.save_calibration(self.config_dir, applied["identifier"], result,
                                                   None, self.install_dir)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr("manager.calibration.save_failed"), str(exc))
            return
        self.detail.setText(tr("manager.calibration.saved", identifier=loaded.source.identifier,
                               revision=loaded.revision[:12]))
        self.save_button.setEnabled(False)

    def done(self, result):
        self.timer.stop()
        if self.calibration().get("active"):
            try:
                self.adapter.send_control(self.config_dir, "calibrate-cancel")
            except (OSError, RuntimeError, ValueError):
                pass
        super().done(result)
