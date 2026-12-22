"""Optional Qt host of the shared Cairo overlay painter.

Used by the Qt floating overlay and the manager's static previews. It paints
supplied feedback and reads local icon assets only; it does not bind sockets,
import the driver, or evaluate commands or display queries.
"""
from __future__ import annotations

import math
import os

import cairo
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter
from PySide6.QtWidgets import QWidget

from dialpad_painter import LIST_MARGIN, PAINTED_D, OverlayState, list_size, paint_dial, paint_list
from dialpad_skins import builtin_skins, DEFAULT_SKIN, resolve_skin, skin_from_payload

# The dial's square in the window, in logical pixels.
BOX_WIDTH = 275
BOX_HEIGHT = 275
DIAL_SCALE = BOX_WIDTH / PAINTED_D


def draw_qt_icon(cr, name, x, y, size, color):
    """Paint a local or themed icon recoloured with ``color``; False if there is none."""
    if not name:
        return False
    if os.path.isfile(name):
        icon = QIcon(name)
    elif os.path.isabs(name) or "/" in name or "\\" in name:
        return False
    else:
        icon = QIcon.fromTheme(name)
    if icon.isNull():
        return False
    pixels = max(1, math.ceil(abs(cr.user_to_device_distance(size, 0)[0])))
    image = icon.pixmap(QSize(pixels, pixels)).toImage()
    if image.isNull():
        return False
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    # QImage's premultiplied ARGB32 has Cairo's native-endian ARGB32 layout.
    data = bytearray(image.constBits())
    mask = cairo.ImageSurface.create_for_data(data, cairo.FORMAT_ARGB32, image.width(), image.height(),
                                              image.bytesPerLine())
    cr.save()
    cr.translate(x, y)
    cr.scale(size / image.width(), size / image.height())
    cr.set_source_rgba(*color)
    cr.mask_surface(mask, 0, 0)
    cr.restore()
    return True


class OverlayCanvas(QWidget):
    """The dial (and, with ``show_list``, a group's list beside it), without
    transport or window policy. Feedback attributes mirror ``OverlayState``."""

    def __init__(self, parent=None, *, background=Qt.GlobalColor.transparent, show_list=False):
        super().__init__(parent)
        self.state = OverlayState()
        self.skin = resolve_skin(builtin_skins(), DEFAULT_SKIN)
        self.labels = None
        self.background = QColor(background)
        self.show_list = show_list
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._resize()

    @property
    def enabled(self):
        return self.state.enabled

    @enabled.setter
    def enabled(self, value):
        self.state.enabled = bool(value)

    def set_feedback(self, payload):
        """Apply feedback, retaining ring structure and identity on partial packets."""
        self.state.apply(payload)
        appearance = payload.get("appearance")
        if isinstance(appearance, dict):
            self.skin = skin_from_payload(appearance.get("skin"))
        self.setToolTip("\n".join(title for title in self.state.titles if title))
        self._resize()
        self.update()

    def _resize(self):
        width = BOX_WIDTH
        if self.show_list:
            size = list_size(self.state)
            if size is not None:
                width += round((size[0] - LIST_MARGIN) * DIAL_SCALE)
        self.setFixedSize(width, BOX_HEIGHT)

    def paintEvent(self, event):
        ratio = self.devicePixelRatioF()
        width, height = math.ceil(self.width() * ratio), math.ceil(self.height() * ratio)
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
        surface.set_device_scale(ratio, ratio)
        cr = cairo.Context(surface)
        if self.background.alpha():
            cr.set_source_rgba(self.background.redF(), self.background.greenF(), self.background.blueF(),
                               self.background.alphaF())
            cr.paint()
        paint_dial(cr, self.state, self.skin, 0, 0, BOX_WIDTH, draw_qt_icon, self.labels)
        if self.show_list:
            size = list_size(self.state)
            if size is not None:
                top = max(0, (BOX_HEIGHT - size[1] * DIAL_SCALE) / 2)
                paint_list(cr, self.state, self.skin, BOX_WIDTH - LIST_MARGIN * DIAL_SCALE, top, DIAL_SCALE,
                           draw_qt_icon, self.labels)
        surface.flush()
        image = QImage(surface.get_data(), width, height, surface.get_stride(),
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.drawImage(0, 0, image)
        painter.end()


def _state_property(name):
    return property(lambda self: getattr(self.state, name), doc=f"OverlayState.{name}")


for _name in ("title", "titles", "icons", "selected_index", "center_pressed", "value",
              "value_angle_start", "unit", "group", "active"):
    setattr(OverlayCanvas, _name, _state_property(_name))