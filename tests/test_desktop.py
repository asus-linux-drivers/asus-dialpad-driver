"""Focused-window backends and touchpad send-events control, without a desktop."""

import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import threading
import unittest
from unittest import mock

from dialpad_desktop import (
    DBUS_INTERFACE, DBUS_NAME, DESKTOP_INTROSPECTION, KWIN_PLUGIN_NAME,
    ActiveWindow, KWinScript, SendEventsMethod,
    TouchpadSendEvents, WindowBackend, binary_from_pid, compositor_backends,
    handle_desktop_call, hyprland_instance, hyprland_instance_for_display, kwin_script_text,
    niri_socket, send_events_methods, sway_socket, uses_gnome_input_sources,
)

DEAD_PID = 4194305  # above the kernel's maximum pid
SELF = os.readlink("/proc/self/exe")


class SocketDirectory(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name)
        self.listeners = []

    def bind(self, name):
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.runtime / name))
        listener.listen(1)
        self.listeners.append(listener)
        self.addCleanup(listener.close)
        return str(self.runtime / name), listener


class CompositorDiscoveryTests(SocketDirectory):
    def environ(self, **values):
        return {"XDG_RUNTIME_DIR": str(self.runtime), "WAYLAND_DISPLAY": "wayland-1",
                "XDG_SESSION_TYPE": "wayland", **values}

    def test_niri_socket_follows_the_service_display_and_a_live_compositor(self):
        live, _ = self.bind(f"niri.wayland-1.{os.getpid()}.sock")
        self.bind(f"niri.wayland-1.{DEAD_PID}.sock")
        self.bind(f"niri.wayland-2.{os.getpid()}.sock")
        (self.runtime / f"niri.wayland-1.{os.getppid()}.sock").write_text("not a socket")
        self.assertEqual(niri_socket(self.environ()), live)
        self.assertIsNone(niri_socket(self.environ(WAYLAND_DISPLAY="wayland-9")))
        self.assertIsNone(niri_socket({"WAYLAND_DISPLAY": "wayland-1"}))
        self.assertEqual(niri_socket(self.environ(NIRI_SOCKET=live, WAYLAND_DISPLAY="wayland-9")), live)

    def test_ambiguous_niri_sockets_are_not_guessed(self):
        self.bind(f"niri.wayland-1.{os.getpid()}.sock")
        self.bind(f"niri.wayland-1.{os.getppid()}.sock")
        self.assertIsNone(niri_socket(self.environ()))

    def test_niri_backend_queries_the_compositor_over_its_socket(self):
        path, listener = self.bind(f"niri.wayland-1.{os.getpid()}.sock")
        requests = []

        def serve():
            connection, _ = listener.accept()
            with connection:
                requests.append(connection.makefile("rb").readline())
                window = {"id": 6, "pid": os.getpid(), "title": "Editor", "app_id": "code"}
                connection.sendall(json.dumps({"Ok": {"FocusedWindow": window}}).encode() + b"\n")

        server = threading.Thread(target=serve)
        server.start()
        backends = compositor_backends(self.environ(), "wayland", which=lambda _: None)
        self.assertEqual([backend.name for backend in backends], ["niri"])
        self.assertEqual(backends[0].query(), (SELF, "Editor"))
        server.join(2)
        self.assertEqual(json.loads(requests[0]), "FocusedWindow")

    def test_hyprland_instance_matches_running_wayland_display(self):
        instances = [
            {"instance": "other", "wl_socket": "wayland-0"},
            {"instance": "current", "wl_socket": "wayland-1"},
        ]
        session = {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-1"}
        self.assertEqual(hyprland_instance_for_display(session, instances), "current")
        self.assertIsNone(hyprland_instance_for_display({**session, "WAYLAND_DISPLAY": "wayland-2"}, instances))
        self.assertIsNone(hyprland_instance_for_display({**session, "XDG_SESSION_TYPE": "x11"}, instances))
        self.assertIsNone(hyprland_instance_for_display({"XDG_SESSION_TYPE": "wayland"}, instances))
        self.assertIsNone(hyprland_instance_for_display(session, instances + [instances[1]]))

    def test_hyprland_backend_passes_the_matched_instance_explicitly(self):
        commands = []

        def runner(command):
            commands.append(command)
            if command[-2:] == ["instances", "-j"]:
                return json.dumps([{"instance": "sig", "wl_socket": "wayland-1"}])
            return json.dumps({"pid": os.getpid(), "title": "Hypr window"})

        self.assertEqual(hyprland_instance(self.environ(), runner, lambda _: "/usr/bin/hyprctl"), "sig")
        backends = compositor_backends(self.environ(), "wayland", runner=runner,
                                       which=lambda name: "/usr/bin/hyprctl" if name == "hyprctl" else None)
        self.assertEqual([backend.name for backend in backends], ["hyprland"])
        self.assertEqual(backends[0].query(), (SELF, "Hypr window"))
        self.assertEqual(commands[-1], ["hyprctl", "--instance", "sig", "activewindow", "-j"])

    def test_sway_backend_uses_the_discovered_socket(self):
        path, _ = self.bind(f"sway-ipc.{os.getuid()}.{os.getpid()}.sock")
        self.assertEqual(sway_socket(self.environ()), path)
        tree = {"nodes": [{"nodes": [], "floating_nodes": [
            {"focused": True, "pid": os.getpid(), "name": "Sway window"}]}]}
        commands = []

        def runner(command):
            commands.append(command)
            return json.dumps(tree)

        backends = compositor_backends(self.environ(), "wayland", runner=runner,
                                       which=lambda name: "/usr/bin/swaymsg" if name == "swaymsg" else None)
        self.assertEqual([backend.name for backend in backends], ["sway"])
        self.assertEqual(backends[0].query(), (SELF, "Sway window"))
        self.assertEqual(commands[-1], ["swaymsg", "-s", path, "-t", "get_tree"])

    def test_x11_uses_only_the_display_query(self):
        backends = compositor_backends(self.environ(), "x11", x11_query=lambda: ("/bin/x", "X"))
        self.assertEqual([(backend.name, backend.max_failures) for backend in backends], [("x11", None)])
        self.assertEqual(compositor_backends(self.environ(), "x11"), [])


class ActiveWindowTests(unittest.TestCase):
    def test_backends_are_tried_in_order_and_failures_are_latched(self):
        calls = []

        def broken():
            calls.append("broken")
            raise OSError("no compositor")

        def empty():
            calls.append("empty")
            return None, None

        window = ActiveWindow([WindowBackend("broken", broken), WindowBackend("empty", empty),
                               WindowBackend("working", lambda: ("/usr/bin/app", "Title"))])
        self.assertEqual(window.query(), ("/usr/bin/app", "Title"))
        self.assertEqual(window.query(), ("/usr/bin/app", "Title"))
        self.assertEqual(calls, ["broken", "empty", "empty"])

    def test_unlimited_backend_keeps_retrying(self):
        attempts = []

        def flaky():
            attempts.append(1)
            if len(attempts) < 3:
                raise RuntimeError("transient")
            return None, "Recovered"

        window = ActiveWindow([WindowBackend("x11", flaky, None)])
        self.assertEqual([window.query() for _ in range(3)], [(None, None), (None, None), (None, "Recovered")])


class SendEventsTests(unittest.TestCase):
    def test_first_successful_method_stops_the_chain(self):
        calls = []
        methods = [
            SendEventsMethod("first", lambda value: calls.append(("first", value))),
            SendEventsMethod("second", lambda value: calls.append(("second", value))),
        ]
        control = TouchpadSendEvents(methods)
        self.assertEqual(control.set(False), "first")
        self.assertEqual(calls, [("first", False)])

    def test_failed_method_is_latched_and_the_next_one_is_used(self):
        calls = []

        def broken(value):
            calls.append(("broken", value))
            raise OSError("missing")

        control = TouchpadSendEvents([SendEventsMethod("broken", broken),
                                      SendEventsMethod("working", lambda value: calls.append(("working", value)))])
        self.assertEqual(control.set(False), "working")
        self.assertEqual(control.set(True), "working")
        self.assertEqual(calls, [("broken", False), ("working", False), ("working", True)])
        self.assertIsNone(TouchpadSendEvents([]).set(True))

    def run_methods(self, environ, session, value):
        commands = []

        def runner(command, **kwargs):
            commands.append(command)

        tools = {"gsettings", "qdbus6", "xinput", "synclient"}
        methods = send_events_methods(environ, session, touchpad_name="Touchpad", touchpad_event="8",
                                      runner=runner, which=lambda name: f"/usr/bin/{name}" if name in tools else None)
        for method in methods:
            method.apply(value)
        return [method.name for method in methods], commands

    def test_gsettings_is_used_only_in_a_gnome_session(self):
        names, _ = self.run_methods({"XDG_CURRENT_DESKTOP": "niri"}, "wayland", False)
        self.assertEqual(names, ["kwin"])
        names, commands = self.run_methods({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "wayland", False)
        self.assertEqual(names, ["gsettings", "kwin"])
        self.assertEqual(commands[0][-1], "disabled")

    def test_x11_methods_disable_the_touchpad_with_the_right_values(self):
        names, commands = self.run_methods({}, "x11", False)
        self.assertEqual(names, ["kwin", "xinput", "synclient"])
        self.assertEqual(commands[1], ["xinput", "disable", "Touchpad"])
        self.assertEqual(commands[2], ["synclient", "TouchpadOff=1"])
        _, commands = self.run_methods({}, "x11", True)
        self.assertEqual(commands[0][-1], "true")
        self.assertEqual(commands[2], ["synclient", "TouchpadOff=0"])

    def test_gnome_detection_prefers_the_current_desktop(self):
        self.assertFalse(uses_gnome_input_sources({"XDG_CURRENT_DESKTOP": "Hyprland", "DESKTOP_SESSION": "ubuntu"}))
        self.assertFalse(uses_gnome_input_sources({"XDG_CURRENT_DESKTOP": "KDE"}))
        self.assertTrue(uses_gnome_input_sources({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}))
        self.assertTrue(uses_gnome_input_sources({"DESKTOP_SESSION": "gnome-xorg"}))
        self.assertFalse(uses_gnome_input_sources({}))


class FakeKWin:
    def __init__(self, script_id=7, fail_start=False):
        self.calls = []
        self.script_id = script_id
        self.fail_start = fail_start

    def call(self, service, path, interface, method, args):
        self.calls.append((method, args))
        self.assert_target = (service, path, interface)
        if method == "loadScript":
            return (self.script_id,)
        if method == "start" and self.fail_start:
            raise OSError("start failed")
        return ()


class KWinScriptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "asus-dialpad-driver" / "kwin-active-window.js"

    def test_load_replaces_a_stale_script_and_unload_removes_it(self):
        bus = FakeKWin()
        script = KWinScript(bus, self.path)
        self.assertEqual(script.load(), 7)
        self.assertEqual(bus.assert_target, ("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting"))
        self.assertEqual(bus.calls, [("unloadScript", (KWIN_PLUGIN_NAME,)),
                                     ("loadScript", (str(self.path), KWIN_PLUGIN_NAME)), ("start", ())])
        self.assertIn(json.dumps(DBUS_NAME), self.path.read_text())
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        script.unload()
        self.assertEqual(bus.calls[-1], ("unloadScript", (KWIN_PLUGIN_NAME,)))
        self.assertFalse(self.path.exists())

    def test_refused_or_unstarted_scripts_are_not_left_behind(self):
        with self.assertRaises(RuntimeError):
            KWinScript(FakeKWin(script_id=-1), self.path).load()
        self.assertFalse(self.path.exists())
        bus = FakeKWin(fail_start=True)
        with self.assertRaises(OSError):
            KWinScript(bus, self.path).load()
        self.assertEqual(bus.calls[-1], ("unloadScript", (KWIN_PLUGIN_NAME,)))
        self.assertFalse(self.path.exists())

    def test_session_without_kwin_leaves_no_script_file(self):
        class NoKWin:
            def call(self, *args):
                raise OSError("org.kde.KWin was not provided by any .service files")

        with self.assertRaises(OSError):
            KWinScript(NoKWin(), self.path).load()
        self.assertFalse(self.path.exists())

    def test_updated_program_still_matches_its_installed_path(self):
        with mock.patch("dialpad_desktop.os.readlink", return_value="/usr/bin/code (deleted)"):
            self.assertEqual(binary_from_pid(123), "/usr/bin/code")

    def test_shared_runtime_directory_is_refused(self):
        self.path.parent.mkdir(mode=0o755)
        self.path.parent.chmod(0o755)
        with self.assertRaises(PermissionError):
            KWinScript(FakeKWin(), self.path).load()

    def test_script_reports_pid_and_caption_and_dispatch_resolves_the_binary(self):
        text = kwin_script_text()
        self.assertIn("window.pid", text)
        self.assertIn('"SetActiveWindow", String(pid), String(caption)', text)
        windows = []
        self.assertTrue(handle_desktop_call("SetActiveWindow", (str(os.getpid()), "Doc"), lambda *w: windows.append(w)))
        self.assertTrue(handle_desktop_call("SetActiveWindow", ("0", ""), lambda *w: windows.append(w)))
        self.assertFalse(handle_desktop_call("Toggle", (), lambda *w: windows.append(w)))
        self.assertEqual(windows, [(SELF, "Doc"), (None, None)])

    def test_kwin_string_payload_is_accepted_and_updates_the_window(self):
        try:
            from gi.repository import Gio, GLib
        except ImportError:
            self.skipTest("PyGObject is unavailable")

        node = Gio.DBusNodeInfo.new_for_xml(DESKTOP_INTROSPECTION)
        method = node.lookup_interface(DBUS_INTERFACE).lookup_method("SetActiveWindow")
        signature = "(" + "".join(arg.signature for arg in method.in_args) + ")"
        # What the script sends: String() of an int32 or of a double, never a bare number.
        for pid, caption, expected in ((str(os.getpid()), "Doc", (SELF, "Doc")),
                                       (f"{os.getpid()}.0", "Doc", (SELF, "Doc")),
                                       ("-1", "Unknown", (None, "Unknown")),
                                       ("0", "", (None, None))):
            with self.subTest(pid=pid):
                params = GLib.Variant("(ss)", (pid, caption))
                self.assertTrue(params.is_of_type(GLib.VariantType(signature)), signature)
                update = mock.Mock()
                self.assertTrue(handle_desktop_call(method.name, params.unpack(), update))
                update.assert_called_once_with(*expected)


if __name__ == "__main__":
    unittest.main()
