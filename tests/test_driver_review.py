"""Driver keymap preparation and icon co-activation without hardware or a display."""
import ast
import logging
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest import mock

from libevdev import EV_KEY

try:
    from xkbcommon import xkb
except ImportError:  # The Python 3.10 CI job installs no xkbcommon binding.
    xkb = None

SOURCE = Path(__file__).resolve().parents[1] / "dialpad.py"
DRIVER = compile(ast.Module(body=[
    node for node in ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE)).body
    if isinstance(node, ast.FunctionDef) and node.name in {
        "are_modifier_keys_pressed", "resolve_coactivators", "prepare_virtual_device",
    }], type_ignores=[]), str(SOURCE), "exec")


class KeyboardLayoutTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = SimpleNamespace()
        self.namespace = {
            "display": None, "X11_LIBS_AVAILABLE": False, "xkb": xkb, "EV_KEY": EV_KEY,
            "runtime": SimpleNamespace(current=self.snapshot), "pressed_keys": frozenset(), "keyboard": "3",
            "subprocess": subprocess, "log": logging.getLogger(__name__),
        }
        exec(DRIVER, self.namespace)

    def require(self, names, context):
        self.snapshot.coactivators = self.namespace["resolve_coactivators"](names, context)
        return self.snapshot.coactivators

    def test_x11_coactivators_accept_every_mapped_key_without_an_evdev_keyboard(self):
        # Shift has both ordinary keys and a third, remapped key. Zero pads empty slots.
        display = mock.Mock()
        display.get_modifier_mapping.return_value = [
            [50, 62, 66, 0], [], [37, 105, 0, 0], [64, 108, 0, 0], [], [], [], []]
        connection = mock.Mock()
        self.namespace.update(display=display, X11_LIBS_AVAILABLE=True, xkb_conn=connection)
        required = self.require(("Shift", "Control", "Alt"), {})
        pressed = self.namespace["are_modifier_keys_pressed"]
        for keycodes, allowed in (
            ((50, 37, 64), True), ((62, 105, 108), True), ((66, 37, 108), True),
            ((62, 108), False), ((37, 64), False), ((), False),
        ):
            with self.subTest(keycodes=keycodes):
                mask = bytearray(32)
                for code in keycodes:
                    mask[code // 8] |= 1 << (code % 8)
                connection.core.QueryKeymap.return_value.reply.return_value.keys = mask
                self.assertEqual(pressed(required), allowed)
        self.assertTrue(pressed(self.require((), {})))

    @unittest.skipIf(xkb is None, "xkbcommon is not installed")
    def test_wayland_coactivators_accept_both_sides_and_require_every_modifier(self):
        # Compile a real keymap in memory; no compositor or input device needed.
        keymap = xkb.Context().keymap_new_from_names(rules="evdev", model="pc105", layout="us", options="")
        required = self.require(("Shift", "Control", "Alt"), {"keyboard_state": keymap.state_new()})
        for keys, allowed in (
            ((EV_KEY.KEY_LEFTSHIFT, EV_KEY.KEY_LEFTCTRL, EV_KEY.KEY_LEFTALT), True),
            ((EV_KEY.KEY_RIGHTSHIFT, EV_KEY.KEY_RIGHTCTRL, EV_KEY.KEY_RIGHTALT), True),
            ((EV_KEY.KEY_RIGHTSHIFT, EV_KEY.KEY_LEFTCTRL, EV_KEY.KEY_RIGHTALT), True),
            ((EV_KEY.KEY_RIGHTSHIFT, EV_KEY.KEY_RIGHTALT), False),
            ((EV_KEY.KEY_LEFTCTRL, EV_KEY.KEY_LEFTALT), False),
        ):
            with self.subTest(keys=keys):
                self.namespace["pressed_keys"] = frozenset(keys)
                self.assertEqual(self.namespace["are_modifier_keys_pressed"](required), allowed)

    def test_failed_setxkbmap_does_not_block_or_repeat_preparation(self):
        caps = frozenset({EV_KEY.KEY_A})
        prepared = SimpleNamespace(capabilities=caps, settings={"coactivator_names": ()})
        previous = SimpleNamespace(device=object(), capabilities=caps)
        for error in (FileNotFoundError("setxkbmap"), subprocess.CalledProcessError(1, "setxkbmap")):
            with self.subTest(error=error):
                self.namespace.update(x11_last_set_layout=None, display=mock.Mock(), display_var=":1")
                with (mock.patch.object(subprocess, "run", side_effect=error) as run,
                      self.assertLogs(__name__, "WARNING") as logs):
                    for layout in ("de", "de", "us"):
                        context = {"set_x11_layout": True, "layout_name": layout}
                        device, _, _ = self.namespace["prepare_virtual_device"](prepared, context, previous)
                        self.assertIs(device, previous.device)
                self.assertEqual([call.args[0][1] for call in run.call_args_list], ["de", "us"])
                self.assertEqual(len(logs.output), 2)


if __name__ == "__main__":
    unittest.main()
