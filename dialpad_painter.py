"""Cairo painting of the floating DialPad overlay, independent of any toolkit.

The GTK layer-shell overlay, the Qt overlay and the manager's previews all
paint through ``paint_dial()`` and ``paint_list()`` on a Cairo context, so a
skin looks the same everywhere. Geometry and drawing order are ported from
Turnpad's ``overlay/painter.py``; what is shown comes from the driver's
``/tmp/dialpad.sock`` feedback, kept by ``OverlayState``. Icons are drawn by a
host callback ``draw_icon(cr, name, x, y, size, rgba)``; text uses Pango when
PyGObject provides it (font fallback for every script) and Cairo's own text
otherwise.
"""
from __future__ import annotations

import json
import math
import os

import cairo

from dialpad_icons import BACK_ICON, icon_for_title

try:
    import gi

    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    from gi.repository import Pango, PangoCairo
except (ImportError, ValueError):
    Pango = PangoCairo = None

DIAL_R = 180
OUTER_R = 162
ICON_R = 113
BUBBLE_R = 27
HIGHLIGHT_R = 152
GAUGE_R = 136
GAUGE_W = 11
CENTER_R = 70
ICON_SIZE = 20
CENTER_ICON_SIZE = 26
GAUGE_START = 0.75 * math.pi
GAUGE_SWEEP = 1.5 * math.pi
DETENTS = 24
# The disc with its shadow: the square a dial is painted into.
PAINTED_D = 2 * (OUTER_R + 20)
# A group's list beside the dial.
LIST_W = 232
LIST_ROW_H = 40
LIST_HEADER_H = 34
LIST_FOOTER_H = 22
LIST_PAD = 8
LIST_MARGIN = 12
LIST_RADIUS = 18
LIST_ICON_SIZE = 18
LIST_ROWS_MAX = 7
FONT = "Sans"
# Host-translated texts; these English ones are the defaults.
LABELS = {
    "dialpad": "DialPad",
    "choose": "Choose a function",
    "release": "Release to select",
    "list": "Turn to move, centre to choose",
    "back": "Back",
}


class OverlayState:
    """The overlay's picture of the driver, from its feedback datagrams.

    A packet may carry only some keys: the ring's titles and icons, the
    selected index and the open group's list survive packets without them.
    ``title`` is the display text and never identifies the selection.
    """

    def __init__(self):
        self.enabled = True
        self.title = None
        self.titles = []
        self.icons = []
        self.selected_index = None
        self.center_pressed = False
        self.value = None
        self.value_angle_start = None
        self.unit = None
        self.value_show_only_progress = True
        # The open group's list: {"title", "items", "icons", "index"} (-1 = back).
        self.group = None
        # A confirmed function turns: its gauge replaces the menu.
        self.active = False
        self.appearance = None

    def apply(self, payload: dict) -> None:
        if payload.get("enabled") is not None:
            self.enabled = bool(payload["enabled"])
        value = payload.get("value")
        if payload.get("input") == "center":
            self.center_pressed = bool(value)
            if self.value_show_only_progress is True:
                self.value = self.value_angle_start = self.unit = None
        else:
            self.center_pressed = False
            self.value = value
            self.value_angle_start = payload.get("value_angle_start")
            self.unit = payload.get("unit")
        self.value_show_only_progress = payload.get("value_show_only_progress")
        if "selected_index" in payload:
            self.selected_index = payload["selected_index"]
        if isinstance(payload.get("titles"), list):
            self.titles = payload["titles"]
        if isinstance(payload.get("icons"), list):
            self.icons = payload["icons"]
        if "group" in payload:
            group = payload["group"]
            self.group = group if isinstance(group, dict) and isinstance(group.get("items"), list) else None
        if "active" in payload:
            self.active = bool(payload["active"])
        if isinstance(payload.get("appearance"), dict):
            self.appearance = payload["appearance"]
        self.title = payload.get("title")

    @property
    def count(self) -> int:
        return max(len(self.titles), len(self.icons))


def parse_feedback(datagram: bytes):
    """One /tmp/dialpad.sock datagram (one JSON object), or None if it is not one."""
    try:
        payload = json.loads(datagram.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def default_skin():
    return resolve_skin(load_skins(), DEFAULT_SKIN)


def _no_icon(_cr, _name, _x, _y, _size, _color):
    return False


def _icon(draw_icon, cr, configured, title, x, y, size, color):
    """A configured icon, else (also when it cannot be drawn) one matching the title."""
    if not (configured and draw_icon(cr, configured, x, y, size, color)):
        draw_icon(cr, icon_for_title(title), x, y, size, color)


def _truncate(text, length):
    text = " ".join(str(text or "").split())
    return text[: length - 1] + "…" if len(text) > length else text


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _text(cr, text, x, y, size, color, bold=False, align="center"):
    """Text vertically centred on y; x is its left, centre or right end."""
    if not text:
        return
    cr.save()
    cr.set_source_rgba(*color)
    if PangoCairo is not None:
        layout = PangoCairo.create_layout(cr)
        font = Pango.FontDescription.from_string(FONT)
        font.set_weight(Pango.Weight.BOLD if bold else Pango.Weight.NORMAL)
        font.set_absolute_size(size * Pango.SCALE)
        layout.set_font_description(font)
        layout.set_text(text, -1)
        _ink, logical = layout.get_pixel_extents()
        shift = {"right": logical.width, "center": logical.width / 2}.get(align, 0)
        cr.move_to(x - shift, y - logical.height / 2)
        PangoCairo.show_layout(cr, layout)
    else:
        cr.select_font_face(FONT, cairo.FONT_SLANT_NORMAL,
                            cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(size)
        extents = cr.text_extents(text)
        shift = {"right": extents.width, "center": extents.width / 2}.get(align, 0)
        cr.move_to(x - shift - extents.x_bearing, y + extents.height / 2)
        cr.show_text(text)
    cr.restore()


def _radial(cr, x, y, inner, outer, alpha):
    gradient = cairo.RadialGradient(x, y, inner, x, y, outer)
    gradient.add_color_stop_rgba(0, 0, 0, 0, alpha)
    gradient.add_color_stop_rgba(1, 0, 0, 0, 0)
    cr.new_path()
    cr.arc(x, y, outer, 0, 2 * math.pi)
    cr.set_source(gradient)
    cr.fill()


def _linear(top, bottom, first, second, x=DIAL_R):
    gradient = cairo.LinearGradient(x, top, x, bottom)
    gradient.add_color_stop_rgba(0, *first)
    gradient.add_color_stop_rgba(1, *second)
    return gradient


def _wedge(cr, inner, outer, start, end):
    cr.new_path()
    cr.move_to(DIAL_R + math.cos(start) * inner, DIAL_R + math.sin(start) * inner)
    cr.arc(DIAL_R, DIAL_R, outer, start, end)
    cr.arc_negative(DIAL_R, DIAL_R, inner, end, start)
    cr.close_path()


def _rounded_rect(cr, x, y, width, height, radius):
    cr.new_sub_path()
    cr.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
    cr.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
    cr.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
    cr.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _polygon(cr, cx, cy, radius, sides, rotation):
    for index in range(sides):
        angle = rotation + index / sides * 2 * math.pi
        cr.line_to(cx + math.cos(angle) * radius, cy + math.sin(angle) * radius)
    cr.close_path()


def outline_points(outline, cx, cy, radius):
    """Points of a custom outline, clockwise from the top."""
    count = len(outline["points"])
    return [(cx + math.cos(index / count * 2 * math.pi - math.pi / 2) * radius * fraction,
             cy + math.sin(index / count * 2 * math.pi - math.pi / 2) * radius * fraction)
            for index, fraction in enumerate(outline["points"])]


def _smooth_path(cr, points):
    """Closed Catmull-Rom spline through the points, as Bézier curves."""
    count = len(points)
    cr.move_to(*points[0])
    for index in range(count):
        p0, p1, p2, p3 = (points[(index + offset) % count] for offset in (-1, 0, 1, 2))
        cr.curve_to(p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6,
                    p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6, p2[0], p2[1])
    cr.close_path()


def shape_path(cr, cx, cy, radius, skin):
    """Path of the skin's disc outline; radius is half the width."""
    cr.new_path()
    shape = skin.get("shape", "circle")
    if shape == "square":
        _rounded_rect(cr, cx - radius, cy - radius, 2 * radius, 2 * radius, radius * 0.22)
    elif shape == "octagon":
        _polygon(cr, cx, cy, radius / math.cos(math.pi / 8), 8, math.pi / 8)
    elif shape in ("knurled", "scalloped"):
        steps = 120 if shape == "knurled" else 192
        for index in range(steps):
            angle = index / steps * 2 * math.pi
            r = radius - (4 if index % 2 else 0) if shape == "knurled" else radius - 3 + 3 * math.cos(16 * angle)
            cr.line_to(cx + math.cos(angle) * r, cy + math.sin(angle) * r)
        cr.close_path()
    elif shape == "custom" and skin.get("outline"):
        points = outline_points(skin["outline"], cx, cy, radius)
        if skin["outline"]["smooth"]:
            _smooth_path(cr, points)
        else:
            for point in points:
                cr.line_to(*point)
            cr.close_path()
    else:
        cr.arc(cx, cy, radius, 0, 2 * math.pi)


def _tile_path(cr, x, y, r, tile):
    cr.new_path()
    if tile == "square":
        _rounded_rect(cr, x - r * 0.9, y - r * 0.9, r * 1.8, r * 1.8, r * 0.38)
    elif tile == "diamond":
        _polygon(cr, x, y, r * 1.12, 4, -math.pi / 2)
    elif tile == "hexagon":
        _polygon(cr, x, y, r * 1.04, 6, -math.pi / 2)
    else:
        cr.arc(x, y, r, 0, 2 * math.pi)


_images = {}


def _image(path):
    """A background PNG, loaded again when the file changes."""
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    cached = _images.get(path)
    if cached is None or cached[0] != stamp:
        try:
            cached = (stamp, cairo.ImageSurface.create_from_png(path))
        except (cairo.Error, OSError):
            cached = (stamp, None)
        _images[path] = cached
    return cached[1]


def _surface(cr, skin):
    palette = skin["palette"]
    if skin.get("shape", "circle") == "circle":
        _radial(cr, DIAL_R, DIAL_R + 4, OUTER_R - 6, OUTER_R + 16, palette["shadow"])
    else:
        for step in range(5, -1, -1):
            shape_path(cr, DIAL_R, DIAL_R + 4, OUTER_R + step * 2.4 - 4, skin)
            cr.set_source_rgba(0, 0, 0, palette["shadow"] * 0.12)
            cr.fill()
    shape_path(cr, DIAL_R, DIAL_R, OUTER_R, skin)
    cr.set_source(_linear(DIAL_R - OUTER_R, DIAL_R + OUTER_R, palette["surfaceTop"], palette["surfaceBottom"]))
    cr.fill()
    background = skin.get("background")
    image = _image(background["path"]) if background else None
    if image is not None:
        width, height = image.get_width(), image.get_height()
        scale = max(2 * OUTER_R / width, 2 * OUTER_R / height)
        cr.save()
        shape_path(cr, DIAL_R, DIAL_R, OUTER_R, skin)
        cr.clip()
        cr.translate(DIAL_R - width * scale / 2, DIAL_R - height * scale / 2)
        cr.scale(scale, scale)
        cr.set_source_surface(image, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_GOOD)
        cr.paint_with_alpha(background["opacity"])
        cr.restore()
    shape_path(cr, DIAL_R, DIAL_R, OUTER_R - 0.5, skin)
    cr.set_line_width(1)
    cr.set_source_rgba(*palette["rim"])
    cr.stroke()


def _slices(state):
    """(index, title, highlighted, start, end, middle) clockwise from the top."""
    count = state.count
    span = 2 * math.pi / count
    for index in range(count):
        title = state.titles[index] if index < len(state.titles) else None
        icon = state.icons[index] if index < len(state.icons) else None
        start = index * span - math.pi / 2
        used = title is not None or bool(icon)
        yield index, title, used and index == state.selected_index, used, start, start + span, start + span / 2


def _bubbles(cr, state, skin):
    palette, accent = skin["palette"], skin["accent"]
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for _index, _title, active, used, start, end, mid in _slices(state):
        x = DIAL_R + math.cos(mid) * ICON_R
        y = DIAL_R + math.sin(mid) * ICON_R
        if not used:
            cr.new_path()
            cr.arc(x, y, 3, 0, 2 * math.pi)
            cr.set_source_rgba(*palette["freeSlot"])
            cr.fill()
            continue
        if active:
            _wedge(cr, CENTER_R + 8, OUTER_R - 3, start + 0.06, end - 0.06)
            cr.set_source_rgba(accent[0], accent[1], accent[2], 0.07)
            cr.fill()
            cr.new_path()
            cr.set_line_width(4)
            cr.set_source_rgba(*accent)
            cr.arc(DIAL_R, DIAL_R, HIGHLIGHT_R, start + 0.1, end - 0.1)
            cr.stroke()
        tile = skin.get("tile", "circle")
        radius = BUBBLE_R * skin.get("tileSize", 1)
        _tile_path(cr, x, y, radius, tile)
        if active:
            cr.set_source_rgba(*accent)
            cr.fill()
        else:
            cr.set_source_rgba(*palette["bubble"])
            cr.fill()
            if tile == "circle":
                cr.new_path()
                cr.arc(x, y, radius - 0.75, mid + math.pi - 0.55, mid + math.pi + 0.55)
            else:
                _tile_path(cr, x, y, radius - 0.75, tile)
            cr.set_line_width(1.5)
            cr.set_source_rgba(accent[0], accent[1], accent[2], 0.75 if tile == "circle" else 0.5)
            cr.stroke()


def _segments(cr, state, skin):
    palette, accent = skin["palette"], skin["accent"]
    inner, outer = CENTER_R + 8, OUTER_R - 6
    for _index, _title, active, used, start, end, _mid in _slices(state):
        start, end = start + 0.02, end - 0.02
        _wedge(cr, inner, outer, start, end)
        if not used:
            cr.set_source_rgba(*palette["freeSlot"])
            cr.fill()
            continue
        cr.set_source_rgba(*(accent if active else palette["segment"]))
        cr.fill()
        if not active:
            cr.new_path()
            cr.arc(DIAL_R, DIAL_R, inner + 3, start + 0.04, end - 0.04)
            cr.set_line_width(3)
            cr.set_source_rgba(*accent)
            cr.stroke()


def _menu_icons(cr, state, skin, draw_icon):
    for index, title, active, used, _start, _end, mid in _slices(state):
        if not used:
            continue
        x = DIAL_R + math.cos(mid) * ICON_R - ICON_SIZE / 2
        y = DIAL_R + math.sin(mid) * ICON_R - ICON_SIZE / 2
        icon = state.icons[index] if index < len(state.icons) else None
        _icon(draw_icon, cr, icon, title, x, y, ICON_SIZE, skin["palette"]["iconOnColor" if active else "icon"])


def _gauge(cr, state, skin):
    """A confirmed function: a level for percentages, else a wheel's detents."""
    palette, accent = skin["palette"], skin["accent"]
    value = _number(state.value)
    cr.save()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(GAUGE_W)
    cr.new_path()
    if not state.value_show_only_progress and state.unit == "%" and value is not None:
        cr.set_source_rgba(*palette["track"])
        cr.arc(DIAL_R, DIAL_R, GAUGE_R, GAUGE_START, GAUGE_START + GAUGE_SWEEP)
        cr.stroke()
        fraction = max(0.0, min(1.0, value / 100))
        if fraction > 0.005:
            cr.set_source_rgba(*accent)
            cr.arc(DIAL_R, DIAL_R, GAUGE_R, GAUGE_START, GAUGE_START + fraction * GAUGE_SWEEP)
            cr.stroke()
    else:
        cr.set_source_rgba(*palette["track"])
        cr.arc(DIAL_R, DIAL_R, GAUGE_R, 0, 2 * math.pi)
        cr.stroke()
        cr.set_line_width(2)
        for index in range(DETENTS):
            angle = index / DETENTS * 2 * math.pi
            cr.move_to(DIAL_R + math.cos(angle) * (GAUGE_R - 3), DIAL_R + math.sin(angle) * (GAUGE_R - 3))
            cr.line_to(DIAL_R + math.cos(angle) * (GAUGE_R + 3), DIAL_R + math.sin(angle) * (GAUGE_R + 3))
        cr.set_source_rgba(*palette["detent"])
        cr.stroke()
    cr.restore()


def _progress(cr, state, skin, radius):
    """Progress towards the next step of a rotation with a large threshold."""
    value = _number(state.value)
    if not state.value_show_only_progress or value is None:
        return
    fraction = max(-1.0, min(1.0, value / 100))
    if abs(fraction) < 0.01:
        return
    start = math.radians(_number(state.value_angle_start) or 0) - math.pi / 2
    cr.save()
    cr.new_path()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(GAUGE_W if radius == GAUGE_R else 4)
    cr.set_source_rgba(*skin["accent"])
    if fraction > 0:
        cr.arc(DIAL_R, DIAL_R, radius, start, start + fraction * 2 * math.pi)
    else:
        cr.arc_negative(DIAL_R, DIAL_R, radius, start, start + fraction * 2 * math.pi)
    cr.stroke()
    cr.restore()


def _center(cr, state, skin, draw_icon, labels):
    palette, accent = skin["palette"], skin["accent"]
    _radial(cr, DIAL_R, DIAL_R + 2, CENTER_R - 4, CENTER_R + 10, palette["shadow"] * 0.75)
    cr.new_path()
    cr.arc(DIAL_R, DIAL_R, CENTER_R, 0, 2 * math.pi)
    cr.set_source(_linear(DIAL_R - CENTER_R, DIAL_R + CENTER_R, palette["centerTop"], palette["centerBottom"]))
    cr.fill()
    cr.new_path()
    cr.arc(DIAL_R, DIAL_R, CENTER_R - 0.5, 0, 2 * math.pi)
    cr.set_line_width(2.5 if state.center_pressed else 1)
    cr.set_source_rgba(*(accent if state.center_pressed else palette["rim"]))
    cr.stroke()

    title = _truncate(state.title, 14)
    title_size = 13 if len(title) > 10 else 16
    value = _number(state.value)
    if state.active:
        index = state.selected_index
        icon = state.icons[index] if isinstance(index, int) and 0 <= index < len(state.icons) else None
        _icon(draw_icon, cr, icon, state.title, DIAL_R - CENTER_ICON_SIZE / 2,
              DIAL_R - 34 - CENTER_ICON_SIZE / 2, CENTER_ICON_SIZE, accent)
        _text(cr, title, DIAL_R, DIAL_R + 2, title_size, palette["text"], True)
        if not state.value_show_only_progress and state.value is not None:
            shown = f"{state.value:g}" if isinstance(state.value, float) else str(state.value)
            _text(cr, _truncate(shown + (state.unit or ""), 10), DIAL_R, DIAL_R + 27, 18, accent, True)
    elif title:
        group = state.group
        if group is not None:
            index = group.get("index", 0)
            icons = group.get("icons") or []
            icon = BACK_ICON if index < 0 else (icons[index] if 0 <= index < len(icons) else None)
            hint = labels["list"]
        else:
            index = state.selected_index
            icon = state.icons[index] if isinstance(index, int) and 0 <= index < len(state.icons) else None
            hint = labels["release"] if isinstance(index, int) else ""
        _icon(draw_icon, cr, icon, state.title, DIAL_R - CENTER_ICON_SIZE / 2, DIAL_R - 26 - CENTER_ICON_SIZE / 2,
              CENTER_ICON_SIZE, accent)
        _text(cr, title, DIAL_R, DIAL_R + 10, title_size, palette["text"], True)
        _text(cr, _truncate(hint, 30), DIAL_R, DIAL_R + 32, 8.5, palette["muted"], False)
    else:
        _text(cr, labels["dialpad"], DIAL_R, DIAL_R - 8, 13, palette["text"], True)
        _text(cr, _truncate(labels["choose"], 30), DIAL_R, DIAL_R + 14, 9, palette["muted"], False)
    if not state.active and value is not None and not state.value_show_only_progress:
        shown = f"{state.value:g}" if isinstance(state.value, float) else str(state.value)
        _text(cr, _truncate(shown + (state.unit or ""), 10), DIAL_R, DIAL_R + 50, 11, accent, True)


def paint_dial(cr, state, skin=None, x=0, y=0, size=PAINTED_D, draw_icon=None, labels=None):
    """Paint the dial scaled into a size × size square at x, y."""
    if not state.enabled:
        return
    skin = skin or default_skin()
    labels = {**LABELS, **(labels or {})}
    draw_icon = draw_icon or _no_icon
    scale = size / PAINTED_D
    cr.save()
    cr.translate(x + size / 2 - DIAL_R * scale, y + size / 2 - DIAL_R * scale)
    cr.scale(scale, scale)
    _surface(cr, skin)
    if state.active or not state.count:
        _gauge(cr, state, skin)
        _progress(cr, state, skin, GAUGE_R)
    else:
        if skin["menu"] == "segments":
            _segments(cr, state, skin)
        else:
            _bubbles(cr, state, skin)
        _progress(cr, state, skin, HIGHLIGHT_R)
        _menu_icons(cr, state, skin, draw_icon)
    _center(cr, state, skin, draw_icon, labels)
    cr.restore()


def list_size(state):
    """Width and height (unscaled) of the open group's list, or None."""
    if state.group is None or not state.enabled:
        return None
    rows = min(LIST_ROWS_MAX, len(state.group["items"]) + 1)
    return (LIST_W + 2 * LIST_MARGIN,
            LIST_HEADER_H + rows * LIST_ROW_H + 2 * LIST_PAD + LIST_FOOTER_H + 2 * LIST_MARGIN)


def paint_list(cr, state, skin=None, x=0, y=0, scale=1.0, draw_icon=None, labels=None):
    """Paint the open group's list with its top left corner at x, y.

    The first row leads back to the dial; the highlighted row follows the
    driver's index (-1 is that back row).
    """
    size = list_size(state)
    if size is None:
        return
    skin = skin or default_skin()
    labels = {**LABELS, **(labels or {})}
    draw_icon = draw_icon or _no_icon
    palette, accent = skin["palette"], skin["accent"]
    group = state.group
    items = [labels["back"], *(str(item or "") for item in group["items"])]
    icons = group.get("icons") or []
    icons = [BACK_ICON, *(icons[n] if n < len(icons) else None for n in range(len(group["items"])))]
    selected = max(0, min(len(items) - 1, int(group.get("index", 0) or 0) + 1))
    rows = min(LIST_ROWS_MAX, len(items))
    first = max(0, min(len(items) - rows, selected - rows // 2))
    width, height = size
    left = top = LIST_MARGIN
    panel_w, panel_h = width - 2 * LIST_MARGIN, height - 2 * LIST_MARGIN

    cr.save()
    cr.translate(x, y)
    cr.scale(scale, scale)
    for step in range(5, -1, -1):
        grow = step * 1.8 - 3
        cr.new_path()
        _rounded_rect(cr, left - grow, top + 3 - grow, panel_w + 2 * grow, panel_h + 2 * grow, LIST_RADIUS + grow)
        cr.set_source_rgba(0, 0, 0, palette["shadow"] * 0.12)
        cr.fill()
    cr.new_path()
    _rounded_rect(cr, left, top, panel_w, panel_h, LIST_RADIUS)
    cr.set_source(_linear(top, top + panel_h, palette["surfaceTop"], palette["surfaceBottom"], x=0))
    cr.fill()
    cr.new_path()
    _rounded_rect(cr, left + 0.5, top + 0.5, panel_w - 1, panel_h - 1, LIST_RADIUS - 0.5)
    cr.set_line_width(1)
    cr.set_source_rgba(*palette["rim"])
    cr.stroke()
    cr.new_path()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(3)
    cr.set_source_rgba(*accent)
    cr.move_to(left + 2.5, top + LIST_RADIUS + 4)
    cr.line_to(left + 2.5, top + panel_h - LIST_RADIUS - 4)
    cr.stroke()

    header_y = top + LIST_HEADER_H / 2 + 1
    _text(cr, _truncate(str(group.get("title") or "").upper(), 22), left + 18, header_y, 9.5,
          palette["muted"], True, "left")
    if len(items) > rows:
        _text(cr, f"{selected} / {len(items) - 1}", left + panel_w - 18, header_y, 9.5, palette["muted"],
              False, "right")
    for row in range(rows):
        position = first + row
        box_x, box_y = LIST_MARGIN + LIST_PAD, LIST_MARGIN + LIST_HEADER_H + row * LIST_ROW_H
        box_w, box_h = LIST_W - 2 * LIST_PAD, LIST_ROW_H - 4
        highlighted = position == selected
        icon_x, middle = box_x + 22, box_y + box_h / 2
        faded = (row == 0 and first > 0) or (row == rows - 1 and first + rows < len(items))
        cr.push_group()
        cr.new_path()
        if highlighted:
            _rounded_rect(cr, box_x, box_y, box_w, box_h, 12)
            cr.set_source_rgba(*accent)
            cr.fill()
        else:
            cr.arc(icon_x, middle, 14, 0, 2 * math.pi)
            cr.set_source_rgba(*palette["bubble"])
            cr.fill()
        _text(cr, _truncate(items[position], 20), box_x + 44, middle, 13,
              palette["iconOnColor" if highlighted else "text"], highlighted, "left")
        _icon(draw_icon, cr, icons[position], items[position], icon_x - LIST_ICON_SIZE / 2,
              middle - LIST_ICON_SIZE / 2, LIST_ICON_SIZE, palette["iconOnColor" if highlighted else "icon"])
        cr.pop_group_to_source()
        cr.paint_with_alpha(0.4 if faded else 1)
    footer_y = top + LIST_HEADER_H + rows * LIST_ROW_H + LIST_FOOTER_H / 2
    _text(cr, _truncate(labels["list"], 44), left + panel_w / 2, footer_y, 8.5, palette["muted"])
    cr.restore()
