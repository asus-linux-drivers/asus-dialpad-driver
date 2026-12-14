"""The layer-shell overlay never takes the keyboard focus or input (niri, Hyprland, sway, KDE).

GTK and gtk4-layer-shell are replaced by mocks: these checks pin the surface
roles the compositor sees, not GTK's own behavior.
"""

import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest import mock

try:
    import cairo
except ImportError as exc:
    raise unittest.SkipTest("The layer-shell overlay requires pycairo") from exc

import dialpad_overlay_gtk as overlay_gtk


class LayerShellFocusTests(unittest.TestCase):
    def setUp(self):
        self.shell = mock.MagicMock(name="Gtk4LayerShell")
        self.gtk = mock.MagicMock(name="Gtk")
        patches = mock.patch.multiple(overlay_gtk, create=True, Gtk=self.gtk, Gdk=mock.MagicMock(),
                                      GLib=mock.MagicMock(), Gtk4LayerShell=self.shell)
        patches.start()
        self.addCleanup(patches.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.socket_path = str(Path(temporary.name) / "dialpad.sock")
        self.overlay = overlay_gtk.LayerOverlay(None, self.socket_path)
        self.addCleanup(self.overlay.sock.close)
        self.window = self.gtk.Window.return_value

    def send(self, payload):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
            client.sendto(json.dumps(payload).encode(), self.socket_path)
        self.overlay.receive()

    def test_surface_is_an_overlay_layer_without_keyboard_interactivity(self):
        self.shell.set_layer.assert_called_once_with(self.window, self.shell.Layer.OVERLAY)
        self.shell.set_keyboard_mode.assert_called_once_with(self.window, self.shell.KeyboardMode.NONE)
        self.window.set_focusable.assert_called_with(False)

    def test_turning_the_dialpad_on_shows_the_surface_without_asking_for_focus(self):
        self.assertEqual(self.window.set_visible.call_args.args, (False,))
        self.send({"enabled": True, "titles": ["Notifications", "Edit", "Volume", "Scroll", "Brightness"]})
        self.assertEqual(self.window.set_visible.call_args.args, (True,))
        self.assertEqual(self.overlay.state.titles, ["Notifications", "Edit", "Volume", "Scroll", "Brightness"])
        # Nothing requests keyboard interactivity or presents the window when it appears.
        self.shell.set_keyboard_mode.assert_called_once()
        self.window.present.assert_not_called()
        self.window.grab_focus.assert_not_called()
        self.send({"enabled": False})
        self.assertEqual(self.window.set_visible.call_args.args, (False,))

    def test_clicks_and_touches_pass_through_an_empty_input_region(self):
        handlers = {call.args[0]: call.args[1] for call in self.window.connect.call_args_list}
        self.assertEqual(set(handlers) & {"realize", "map"}, {"realize", "map"})
        surface = self.window.get_surface.return_value
        handlers["map"](self.window)
        region = surface.set_input_region.call_args.args[0]
        self.assertIsInstance(region, cairo.Region)
        self.assertEqual(region.num_rectangles(), 0)


if __name__ == "__main__":
    unittest.main()
