"""Desktop integration: focused-window lookup and touchpad send-events control.

Ported from Turnpad's ``desktop/`` package and adapted to this driver. The
user service does not inherit compositor variables such as NIRI_SOCKET,
SWAYSOCK or HYPRLAND_INSTANCE_SIGNATURE, so each compositor is located by the
service's ``WAYLAND_DISPLAY`` and ``XDG_RUNTIME_DIR`` instead. Nothing here
imports hardware or display libraries at module scope; commands and buses are
injectable so the logic is unit tested without a desktop.
"""

from __future__ import annotations

from dataclasses import dataclass
import glob
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import threading
from typing import Callable, Mapping

LOG = logging.getLogger("asus-dialpad-driver")

WindowInfo = tuple  # (binary path or None, title or None)

DBUS_NAME = "io.github.asuslinuxdrivers.DialPad"
DBUS_PATH = "/io/github/asuslinuxdrivers/DialPad"
DBUS_INTERFACE = "io.github.asuslinuxdrivers.DialPad.Desktop"
KWIN_PLUGIN_NAME = "asus-dialpad-driver-active-window"


def run(command, *, env=None, timeout=2.0) -> str:
    """Run a desktop tool; output only, errors raise."""
    return subprocess.check_output(command, stderr=subprocess.DEVNULL, env=env,
                                   timeout=timeout).decode().strip()


def binary_from_pid(pid) -> str | None:
    try:
        path = os.readlink(f"/proc/{int(pid)}/exe")
    except (OSError, TypeError, ValueError):
        return None
    # A program replaced by an update still runs; match its installed path.
    return path.removesuffix(" (deleted)")


def _pid_alive(pid: int) -> bool:
    return Path(f"/proc/{pid}").exists()


def _live_sockets(pattern: str, pid_field: int) -> list[str]:
    """Socket files matching ``pattern`` whose owning process still runs."""
    found = []
    for path in sorted(glob.glob(pattern)):
        try:
            if not stat.S_ISSOCK(os.stat(path).st_mode):
                continue
            pid = int(Path(path).name.split(".")[pid_field])
        except (OSError, ValueError, IndexError):
            continue
        if _pid_alive(pid):
            found.append(path)
    return found


def niri_socket(environ: Mapping[str, str]) -> str | None:
    """niri's IPC socket for this Wayland display: niri.<display>.<pid>.sock."""
    explicit = environ.get("NIRI_SOCKET")
    if explicit and os.path.exists(explicit):
        return explicit
    runtime, display = environ.get("XDG_RUNTIME_DIR"), environ.get("WAYLAND_DISPLAY")
    if not runtime or not display or "/" in display:
        return None
    sockets = _live_sockets(os.path.join(glob.escape(runtime), f"niri.{glob.escape(display)}.*.sock"), -2)
    return sockets[0] if len(sockets) == 1 else None


def sway_socket(environ: Mapping[str, str]) -> str | None:
    """sway's IPC socket: sway-ipc.<uid>.<pid>.sock (one live sway per user)."""
    explicit = environ.get("SWAYSOCK")
    if explicit and os.path.exists(explicit):
        return explicit
    runtime = environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return None
    sockets = _live_sockets(os.path.join(glob.escape(runtime), f"sway-ipc.{os.getuid()}.*.sock"), -2)
    return sockets[0] if len(sockets) == 1 else None


def hyprland_instance_for_display(environ: Mapping[str, str], instances) -> str | None:
    """Match a Hyprland instance to this driver's Wayland display."""
    if environ.get("XDG_SESSION_TYPE", "").casefold() != "wayland":
        return None
    display = environ.get("WAYLAND_DISPLAY")
    if not display:
        return None
    matches = [
        entry["instance"] for entry in instances
        if isinstance(entry, dict) and entry.get("wl_socket") == display
        and isinstance(entry.get("instance"), str) and entry["instance"]
    ]
    return matches[0] if len(matches) == 1 else None


def hyprland_instance(environ: Mapping[str, str], runner=run, which=shutil.which) -> str | None:
    if not environ.get("WAYLAND_DISPLAY") or not which("hyprctl"):
        return None
    try:
        return hyprland_instance_for_display(environ, json.loads(runner(["hyprctl", "instances", "-j"])))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as error:
        LOG.debug("Hyprland instance detection failed: %s", error)
        return None


def niri_request(path: str, request, timeout=1.0):
    """One request over niri's newline-delimited JSON IPC; returns the Ok payload."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(path)
        connection.sendall(json.dumps(request).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            chunk = connection.recv(65536)
            if not chunk:
                break
            data += chunk
            if len(data) > 4 * 1024 * 1024:
                raise ValueError("niri reply exceeds size limit")
    reply = json.loads(data)
    if not isinstance(reply, dict) or "Ok" not in reply:
        raise RuntimeError(f"niri refused {request!r}: {reply!r}")
    return reply["Ok"]


def _window_from(window) -> WindowInfo:
    if not window:
        return None, None
    pid = window.get("pid")
    return (binary_from_pid(pid) if pid else None), window.get("title")


def _focused_sway_window(node):
    """sway names a window's title ``name``; return it in the common shape."""
    if node.get("focused"):
        return {"pid": node.get("pid"), "title": node.get("name")}
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        found = _focused_sway_window(child)
        if found:
            return found
    return None


@dataclass
class WindowBackend:
    name: str
    query: Callable[[], WindowInfo]
    # None retries forever (transient X11 errors); otherwise latched after N errors.
    max_failures: int | None = 1


class ActiveWindow:
    """Ask backends in order; the first one that answers wins."""

    def __init__(self, backends):
        self.backends = list(backends)
        self.failures = {backend.name: 0 for backend in self.backends}

    def query(self) -> WindowInfo:
        for backend in self.backends:
            if backend.max_failures is not None and self.failures[backend.name] >= backend.max_failures:
                continue
            try:
                binary, title = backend.query()
            except Exception as error:
                self.failures[backend.name] += 1
                LOG.debug("%s window lookup failed (%d): %s", backend.name,
                          self.failures[backend.name], error)
                continue
            if binary or title:
                return binary, title
        return None, None


def compositor_backends(environ: Mapping[str, str], session_type: str | None, *,
                        x11_query: Callable[[], WindowInfo] | None = None, runner=run,
                        which=shutil.which) -> list[WindowBackend]:
    """Polling backends for compositors that answer reliably, in priority order.

    An empty list means no compositor IPC was found: the caller then uses the
    KWin script, AT-SPI events or the Plasma 5 query.
    """
    if session_type == "x11":
        return [WindowBackend("x11", x11_query, None)] if x11_query else []
    backends = []
    niri = niri_socket(environ)
    if niri:
        backends.append(WindowBackend(
            "niri", lambda: _window_from(niri_request(niri, "FocusedWindow").get("FocusedWindow"))))
    instance = hyprland_instance(environ, runner, which)
    if instance:
        backends.append(WindowBackend("hyprland", lambda: _window_from(json.loads(
            runner(["hyprctl", "--instance", instance, "activewindow", "-j"])))))
    sway = sway_socket(environ)
    if sway and which("swaymsg"):
        backends.append(WindowBackend("sway", lambda: _window_from(_focused_sway_window(json.loads(
            runner(["swaymsg", "-s", sway, "-t", "get_tree"]))))))
    return backends


def plasma5_backend(qdbus: str | None, runner=run) -> WindowBackend | None:
    """KWin's activeWindow call, which Plasma 6 removed (the KWin script replaces it)."""
    if not qdbus:
        return None

    def query():
        window_id = runner([qdbus, "org.kde.KWin", "/KWin", "org.kde.KWin.activeWindow"])
        path = f"/org/kde/KWin/Window/{window_id}"
        title = runner([qdbus, "org.kde.KWin", path, "org.kde.KWin.Window.caption"])
        pid = runner([qdbus, "org.kde.KWin", path, "org.kde.KWin.Window.pid"])
        return binary_from_pid(pid), title

    return WindowBackend("kde", query)


# --- KDE Plasma 6: a KWin script pushes the active window over D-Bus -----------

KWIN_SCRIPT = """// Written by asus-dialpad-driver: reports the active window to the driver.
var current = null;
function send(window) {
    var pid = 0;
    var caption = "";
    if (window) {
        pid = window.pid || 0;
        caption = window.caption || "";
    }
    // callDBus marshals a JS number as int32 or as a double depending on its
    // value, so the pid travels as a string with a fixed D-Bus type.
    callDBus(%(name)s, %(path)s, %(interface)s, "SetActiveWindow", String(pid), String(caption));
}
function captionChanged() {
    send(current);
}
function report(window) {
    if (current && current.captionChanged) {
        try {
            current.captionChanged.disconnect(captionChanged);
        } catch (error) {
        }
    }
    current = window || null;
    if (current && current.captionChanged) {
        current.captionChanged.connect(captionChanged);
    }
    send(current);
}
var activated = workspace.windowActivated || workspace.clientActivated;
if (activated) {
    activated.connect(report);
}
report(workspace.activeWindow || workspace.activeClient);
"""


def kwin_script_text(name=DBUS_NAME, path=DBUS_PATH, interface=DBUS_INTERFACE) -> str:
    return KWIN_SCRIPT % {"name": json.dumps(name), "path": json.dumps(path),
                          "interface": json.dumps(interface)}


def private_directory(directory: Path) -> None:
    """Create ``directory`` (0700) and refuse one that is not this user's alone."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    status = os.lstat(directory)
    if (not stat.S_ISDIR(status.st_mode) or status.st_uid != os.getuid()
            or stat.S_IMODE(status.st_mode) & 0o077):
        raise PermissionError(f"{directory} is not a private directory of this user")


class KWinScript:
    """Load/unload the script through ``bus.call(service, path, interface, method, args)``."""

    def __init__(self, bus, path: Path):
        self.bus = bus
        self.path = Path(path)
        self.script_id = None

    def _scripting(self, method, *args):
        return self.bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", method, args)

    def load(self) -> int:
        private_directory(self.path.parent)
        self.path.write_text(kwin_script_text(), encoding="utf-8")
        try:
            # A previous driver may have been killed before it unloaded its script.
            self._scripting("unloadScript", KWIN_PLUGIN_NAME)
            reply = self._scripting("loadScript", str(self.path), KWIN_PLUGIN_NAME)
            script_id = int(reply[0]) if reply else -1
            if script_id < 0:
                raise RuntimeError("KWin did not load the script")
        except Exception:
            self._forget_file()
            raise
        self.script_id = script_id
        try:
            self._scripting("start")
        except Exception:
            self.unload()
            raise
        LOG.info("KWin script %s loaded (id %d)", KWIN_PLUGIN_NAME, script_id)
        return script_id

    def unload(self) -> None:
        if self.script_id is None:
            return
        self.script_id = None
        try:
            self._scripting("unloadScript", KWIN_PLUGIN_NAME)
        finally:
            self._forget_file()

    def _forget_file(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


DESKTOP_INTROSPECTION = f"""<node>
  <interface name="{DBUS_INTERFACE}">
    <method name="SetActiveWindow">
      <arg type="s" name="pid" direction="in"/>
      <arg type="s" name="caption" direction="in"/>
    </method>
  </interface>
</node>"""


def handle_desktop_call(method: str, params: tuple, on_window) -> bool:
    """Dispatch a validated D-Bus call; returns False for unknown methods."""
    if method != "SetActiveWindow":
        return False
    pid, caption = params
    try:
        pid = int(float(pid))
    except ValueError:
        pid = 0
    on_window(binary_from_pid(pid) if pid > 0 else None, caption or None)
    return True


class DesktopBus:
    """The driver's session-bus object for desktops that push window changes.

    Runs its own GLib main loop on a private connection; the GNOME/KWin side
    calls ``SetActiveWindow``. Gio is optional: ``start()`` raises ImportError
    without PyGObject and the caller falls back to polling.
    """

    def __init__(self, on_window):
        self.on_window = on_window
        self.connection = None
        self.loop = None
        self.thread = None
        self._registration = None
        self._owner = None

    def start(self, timeout=3.0):
        from gi.repository import Gio, GLib

        ready = threading.Event()
        errors = []
        context = GLib.MainContext.new()

        def call(_connection, _sender, _path, _interface, method, params, invocation):
            try:
                if handle_desktop_call(method, tuple(params.unpack()), self.on_window):
                    invocation.return_value(None)
                else:
                    invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            except Exception as error:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(error))

        def main():
            context.push_thread_default()
            try:
                address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
                self.connection = Gio.DBusConnection.new_for_address_sync(
                    address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                    | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
                node = Gio.DBusNodeInfo.new_for_xml(DESKTOP_INTROSPECTION)
                self._registration = self.connection.register_object(
                    DBUS_PATH, node.interfaces[0], call, None, None)
                reply = self.connection.call_sync(
                    "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                    "RequestName", GLib.Variant("(su)", (DBUS_NAME, 4)), GLib.VariantType("(u)"),
                    Gio.DBusCallFlags.NONE, 3000, None)
                if reply.unpack()[0] not in (1, 4):
                    raise RuntimeError(f"{DBUS_NAME} is owned by another driver instance")
                self.loop = GLib.MainLoop.new(context, False)
            except Exception as error:
                errors.append(error)
                ready.set()
                return
            ready.set()
            self.loop.run()

        self.thread = threading.Thread(target=main, name="dialpad-desktop-bus", daemon=True)
        self.thread.start()
        if not ready.wait(timeout):
            raise TimeoutError("Session bus did not answer")
        if errors:
            raise errors[0]
        return self

    def call(self, service, path, interface, method, args):
        """Synchronous call on the private connection (used by ``KWinScript``)."""
        from gi.repository import Gio, GLib

        signature = {"unloadScript": "(s)", "loadScript": "(ss)", "start": "()"}[method]
        reply = self.connection.call_sync(service, path, interface, method,
                                          GLib.Variant(signature, tuple(args)), None,
                                          Gio.DBusCallFlags.NONE, 3000, None)
        return tuple(reply.unpack())

    def close(self):
        if self.loop is not None:
            self.loop.quit()
        if self.connection is not None:
            try:
                if self._registration:
                    self.connection.unregister_object(self._registration)
                self.connection.close_sync(None)
            except Exception:
                LOG.debug("Desktop bus close failed", exc_info=True)


def kwin_script_path(environ: Mapping[str, str]) -> Path | None:
    runtime = environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return None
    return Path(runtime) / "asus-dialpad-driver" / "kwin-active-window.js"


# --- Touchpad send-events: one desktop-specific method, first success wins ----

@dataclass
class SendEventsMethod:
    name: str
    apply: Callable[[bool], None]
    max_failures: int = 1


def uses_gnome_input_sources(environ: Mapping[str, str]) -> bool:
    """A GNOME session; explicit current-desktop identity wins over login defaults."""
    desktop = environ.get("XDG_CURRENT_DESKTOP", "")
    if desktop:
        return any(name.casefold() in {"gnome", "gnome-classic", "gnome-flashback", "unity"}
                   for name in desktop.split(":"))
    session = environ.get("XDG_SESSION_DESKTOP") or environ.get("DESKTOP_SESSION", "")
    return session.casefold() in {
        "gnome", "gnome-xorg", "gnome-wayland", "gnome-classic", "gnome-flashback",
        "ubuntu", "ubuntu-xorg", "ubuntu-wayland", "unity",
    }


def send_events_methods(environ: Mapping[str, str], session_type: str | None, *,
                        touchpad_name: str | None, touchpad_event: str | None,
                        runner=subprocess.run, which=shutil.which) -> list[SendEventsMethod]:
    """Methods that can stop a touchpad from moving the pointer on this desktop.

    gsettings exits 0 on every desktop with dconf, so it is only used in a GNOME
    session; otherwise its success would hide the method that actually works.
    """
    sudo_user = environ.get("SUDO_USER")
    prefix = ["runuser", "-u", sudo_user] if sudo_user else []

    def command(arguments):
        def apply(value):
            runner(prefix + [part(value) if callable(part) else part for part in arguments],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
        return apply

    methods = []
    if uses_gnome_input_sources(environ) and which("gsettings"):
        methods.append(SendEventsMethod("gsettings", command(
            ["gsettings", "set", "org.gnome.desktop.peripherals.touchpad", "send-events",
             lambda value: "enabled" if value else "disabled"])))
    qdbus = which("qdbus") or which("qdbus6") or which("qdbus-qt6")
    if qdbus and touchpad_event is not None:
        methods.append(SendEventsMethod("kwin", command(
            [qdbus, "org.kde.KWin", f"/org/kde/KWin/InputDevice/event{touchpad_event}",
             "org.freedesktop.DBus.Properties.Set", "org.kde.KWin.InputDevice", "enabled",
             lambda value: "true" if value else "false"])))
    if session_type == "x11" and touchpad_name:
        if which("xinput"):
            methods.append(SendEventsMethod("xinput", command(
                ["xinput", lambda value: "enable" if value else "disable", touchpad_name])))
        if which("synclient"):
            methods.append(SendEventsMethod("synclient", command(
                ["synclient", lambda value: f"TouchpadOff={0 if value else 1}"])))
    return methods


class TouchpadSendEvents:
    """Enable/disable pointer delivery with the first method that succeeds."""

    def __init__(self, methods):
        self.methods = list(methods)
        self.failures = {method.name: 0 for method in self.methods}

    def set(self, enabled: bool) -> str | None:
        for method in self.methods:
            if self.failures[method.name] >= method.max_failures:
                continue
            try:
                method.apply(bool(enabled))
            except Exception as error:
                self.failures[method.name] += 1
                LOG.debug("Touchpad send-events via %s failed: %s", method.name, error)
                continue
            return method.name
        return None
