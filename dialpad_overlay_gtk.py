"""Floating DialPad overlay as a layer-shell surface.

On niri, Hyprland, sway, KDE Plasma and other compositors with the
wlr-layer-shell protocol the overlay is a gtk4-layer-shell surface on the
overlay layer: it never takes keyboard focus (so enabling the DialPad cannot
steal it from the focused window), its input region is empty (clicks reach the
window below) and it is not a window in task switchers. It paints with the
shared ``dialpad_painter`` and reads the driver's ``/tmp/dialpad.sock``
datagrams like the Qt overlay. Ported from Turnpad's ``overlay/layer_shell.py``.

gtk4-layer-shell must be loaded before libwayland-client, so ``run()`` restarts
the program once with LD_PRELOAD set. ``run()`` returns ``EXIT_UNSUPPORTED``
without a Wayland display, PyGObject, gtk4-layer-shell or compositor support;
``dialpad_ui.py`` then starts the Qt overlay instead.
"""
from __future__ import annotations

import ctypes.util
import glob
import logging
import os
import signal
import socket
import sys

import cairo

from dialpad_painter import LIST_MARGIN, PAINTED_D, OverlayState, list_size, paint_dial, paint_list, parse_feedback
from dialpad_skins import skin_from_payload

SOCKET_PATH = "/tmp/dialpad.sock"
NAMESPACE = "asus-dialpad-driver"
EXIT_UNSUPPORTED = 3
# Set when the program restarted itself with the library preloaded, so a
# library that cannot be preloaded does not restart it again and again.
PRELOADED = "DIALPAD_LAYER_SHELL_PRELOADED"
POSITION_MARGIN = 48
log = logging.getLogger("asus-dialpad-driver-ui")

# Bound by run() once the library is preloaded: GTK must not load earlier.
Gdk = GLib = Gtk = Gtk4LayerShell = Rsvg = None


def find_library() -> str | None:
    """gtk4-layer-shell's shared library, as LD_PRELOAD takes it."""
    name = ctypes.util.find_library("gtk4-layer-shell")
    if name:
        return name
    # find_library() needs ldconfig, which is not on every PATH.
    for pattern in ("/usr/lib/libgtk4-layer-shell.so*", "/usr/lib64/libgtk4-layer-shell.so*",
                    "/usr/lib/*-linux-gnu/libgtk4-layer-shell.so*", "/usr/local/lib*/libgtk4-layer-shell.so*"):
        found = sorted(glob.glob(pattern))
        if found:
            return found[0]
    return None


def preload_command(environ, library: str | None, argv: list[str]):
    """(argv, environment) to restart with the library preloaded, or None when
    it is loaded already, was tried, or is not installed."""
    preload = environ.get("LD_PRELOAD", "")
    if not library or environ.get(PRELOADED) or "gtk4-layer-shell" in preload:
        return None
    environment = dict(environ)
    environment["LD_PRELOAD"] = f"{library} {preload}".strip()
    environment[PRELOADED] = "1"
    return argv, environment


def without_preload(environ) -> dict:
    """The environment for a program that must not load gtk4-layer-shell."""
    environment = dict(environ)
    preload = " ".join(item for item in environ.get("LD_PRELOAD", "").split() if "gtk4-layer-shell" not in item)
    if preload:
        environment["LD_PRELOAD"] = preload
    else:
        environment.pop("LD_PRELOAD", None)
    environment.pop(PRELOADED, None)
    return environment


def wants_layer_shell(environ) -> bool:
    """Wayland outside GNOME (whose compositor has no layer-shell), unless DIALPAD_OVERLAY=qt."""
    desktops = environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    return (environ.get("DIALPAD_OVERLAY") != "qt" and bool(environ.get("WAYLAND_DISPLAY"))
            and "GNOME" not in desktops)


_icons = {}


def _icon_source(name):
    """("svg", Rsvg.Handle) or ("image", cairo.ImageSurface) for a theme icon
    name or an absolute path; None when there is nothing to draw."""
    if name in _icons:
        return _icons[name]
    path = None
    if os.path.isabs(name):
        path = name if os.path.isfile(name) else None
    elif "/" not in name and "\\" not in name:
        display = Gdk.Display.get_default()
        theme = Gtk.IconTheme.get_for_display(display) if display is not None else None
        if theme is not None and theme.has_icon(name):
            paintable = theme.lookup_icon(name, None, 64, 1, Gtk.TextDirection.LTR, 0)
            icon_file = paintable.get_file() if paintable is not None else None
            path = icon_file.get_path() if icon_file is not None else None
    source = None
    try:
        if path and path.lower().endswith(".svg") and Rsvg is not None:
            source = ("svg", Rsvg.Handle.new_from_file(path))
        elif path and path.lower().endswith(".png"):
            source = ("image", cairo.ImageSurface.create_from_png(path))
    except Exception:
        log.debug("Cannot read icon %s", path, exc_info=True)
    _icons[name] = source
    return source


def draw_gtk_icon(cr, name, x, y, size, color):
    """Paint an icon recoloured with ``color``, like a symbolic icon; False if there is none."""
    source = _icon_source(name) if name else None
    if source is None:
        return False
    kind, data = source
    cr.save()
    cr.push_group()
    if kind == "svg":
        viewport = Rsvg.Rectangle()
        viewport.x, viewport.y, viewport.width, viewport.height = x, y, size, size
        data.render_document(cr, viewport)
    else:
        cr.translate(x, y)
        cr.scale(size / data.get_width(), size / data.get_height())
        cr.set_source_surface(data, 0, 0)
        cr.paint()
    mask = cr.pop_group()
    cr.set_source_rgba(*color)
    cr.mask(mask)
    cr.restore()
    return True


class LayerOverlay:
    """The overlay surface and the feedback socket it listens on."""

    def __init__(self, labels=None, socket_path=SOCKET_PATH):
        self.state = OverlayState()
        # Hidden until the driver reports the DialPad enabled.
        self.state.enabled = False
        self.skin = skin_from_payload(None)
        self.position, self.scale = "center", 0.75
        self.labels = labels
        self.socket_path = socket_path

        provider = Gtk.CssProvider()
        provider.load_from_string("window.dialpad-overlay { background: none; box-shadow: none; }")
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        window = self.window = Gtk.Window()
        window.add_css_class("dialpad-overlay")
        window.set_decorated(False)
        window.set_resizable(False)
        window.set_focusable(False)
        window.set_can_focus(False)
        Gtk4LayerShell.init_for_window(window)
        Gtk4LayerShell.set_layer(window, Gtk4LayerShell.Layer.OVERLAY)
        Gtk4LayerShell.set_namespace(window, NAMESPACE)
        Gtk4LayerShell.set_keyboard_mode(window, Gtk4LayerShell.KeyboardMode.NONE)
        # Placed against the whole output, not inside the space panels leave.
        Gtk4LayerShell.set_exclusive_zone(window, -1)
        self.area = Gtk.DrawingArea()
        self.area.set_draw_func(self.draw)
        window.set_child(self.area)
        window.connect("realize", self._click_through)
        window.connect("map", self._click_through)

        if os.path.exists(socket_path):
            os.remove(socket_path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(socket_path)
        self.sock.setblocking(False)
        self._watch = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, self.sock.fileno(), GLib.IOCondition.IN,
                                            self.receive)
        log.info("Layer-shell overlay listening on %s", socket_path)
        self.update()

    def _click_through(self, *_args):
        # An empty input region: clicks and touches reach the window below.
        surface = self.window.get_surface()
        if surface is not None:
            surface.set_input_region(cairo.Region())

    def receive(self, *_args):
        # Each datagram is one complete JSON object; read everything queued.
        while True:
            try:
                datagram = self.sock.recv(65536)
            except BlockingIOError:
                break
            except OSError:
                log.exception("Overlay socket failed")
                return GLib.SOURCE_REMOVE
            payload = parse_feedback(datagram)
            if payload is not None:
                self.apply(payload)
        self.update()
        return GLib.SOURCE_CONTINUE

    def apply(self, payload):
        self.state.apply(payload)
        appearance = payload.get("appearance")
        if isinstance(appearance, dict):
            self.skin = skin_from_payload(appearance.get("skin"))
            if appearance.get("position") in ("center", "top", "bottom"):
                self.position = appearance["position"]
            scale = appearance.get("scale")
            if isinstance(scale, (int, float)) and 0.25 <= scale <= 3:
                self.scale = float(scale)

    def _size(self):
        dial = PAINTED_D * self.scale
        size = list_size(self.state)
        if size is None:
            return dial, dial
        return dial + (size[0] - LIST_MARGIN) * self.scale, max(dial, size[1] * self.scale)

    def update(self):
        width, height = (round(value) for value in self._size())
        self.area.set_content_width(width)
        self.area.set_content_height(height)
        for edge in (Gtk4LayerShell.Edge.TOP, Gtk4LayerShell.Edge.BOTTOM):
            anchored = self.position == ("top" if edge == Gtk4LayerShell.Edge.TOP else "bottom")
            Gtk4LayerShell.set_anchor(self.window, edge, anchored)
            Gtk4LayerShell.set_margin(self.window, edge, POSITION_MARGIN if anchored else 0)
        # Hidden surfaces are unmapped: the next show lets the compositor choose the output again.
        self.window.set_visible(self.state.enabled)
        self.area.queue_draw()

    def draw(self, _area, cr, _width, height):
        cr.save()
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.restore()
        dial = PAINTED_D * self.scale
        paint_dial(cr, self.state, self.skin, 0, (height - dial) / 2, dial, draw_gtk_icon, self.labels)
        size = list_size(self.state)
        if size is not None:
            paint_list(cr, self.state, self.skin, dial - LIST_MARGIN * self.scale, (height - size[1] * self.scale) / 2,
                       self.scale, draw_gtk_icon, self.labels)

    def close(self):
        GLib.source_remove(self._watch)
        self.sock.close()
        try:
            os.remove(self.socket_path)
        except OSError:
            pass


def run() -> int:
    """Show the overlay until SIGINT/SIGTERM; EXIT_UNSUPPORTED without layer-shell."""
    global Gdk, GLib, Gtk, Gtk4LayerShell, Rsvg
    if not os.environ.get("WAYLAND_DISPLAY"):
        return EXIT_UNSUPPORTED
    command = preload_command(os.environ, find_library(), list(sys.orig_argv))
    if command:
        argv, environment = command
        os.execve(sys.executable, argv, environment)
    try:
        import gi

        gi.require_version("Gdk", "4.0")
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gtk4LayerShell", "1.0")
        gi.require_foreign("cairo")
        from gi.repository import Gdk, GLib, Gtk, Gtk4LayerShell
    except (ImportError, ValueError):
        log.info("PyGObject with GTK 4 and gtk4-layer-shell is unavailable")
        return EXIT_UNSUPPORTED
    try:
        gi.require_version("Rsvg", "2.0")
        from gi.repository import Rsvg
    except (ImportError, ValueError):
        # Without librsvg's introspection data, SVG icons are not drawn.
        Rsvg = None
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        log.error("Cannot open the Wayland display %s", os.environ.get("WAYLAND_DISPLAY"))
        return 1
    if not Gtk4LayerShell.is_supported():
        log.info("This compositor has no layer-shell")
        return EXIT_UNSUPPORTED

    from dialpad_i18n import initialize_without_qt, overlay_labels

    initialize_without_qt()
    overlay = LayerOverlay(overlay_labels())
    loop = GLib.MainLoop()
    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix

        signal_add = GLibUnix.signal_add
    except (ImportError, ValueError):
        signal_add = GLib.unix_signal_add  # GLib before 2.80
    for number in (signal.SIGINT, signal.SIGTERM):
        signal_add(GLib.PRIORITY_DEFAULT, number, lambda: (loop.quit(), GLib.SOURCE_REMOVE)[1])
    try:
        loop.run()
    finally:
        overlay.close()
    return 0
