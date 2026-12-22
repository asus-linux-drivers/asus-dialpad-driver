"""KDE Plasma (Wayland) and co-activator fixes, run on the actual daemon functions with mocks."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from libevdev import EV_KEY, EV_REL

source = Path(__file__).resolve().parents[1] / "dialpad.py"
functions = {node.name: node for node in ast.parse(source.read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef)}


def load(name, namespace):
    exec(compile(ast.Module([functions[name]], type_ignores=[]), str(source), "exec"), namespace)


class VirtualDeviceTests(unittest.TestCase):

    def setUp(self):
        self.devices = []

        def make_device():
            device = Mock()
            self.devices.append(device)
            return device

        self.namespace = dict(Device=make_device, touchpad_name="ASCF1A03:00 2808:0357 Touchpad",
                              display=None, resolve_coactivators=Mock(return_value=frozenset()),
                              sleep=Mock(), EV_REL=EV_REL, EV_KEY=EV_KEY)
        load("prepare_virtual_device", self.namespace)

    def test_virtual_device_advertises_pointer_capabilities(self):
        # Without REL_X/REL_Y/BTN_LEFT udev tags the device ID_INPUT_KEY only and libinput drops REL_WHEEL.
        wheel = frozenset({EV_REL.REL_WHEEL, EV_REL.REL_WHEEL_HI_RES})
        prepared = SimpleNamespace(settings={"coactivator_names": ()}, capabilities=wheel)
        output, capabilities, _ = self.namespace["prepare_virtual_device"](prepared, {}, None)

        device, = self.devices
        enabled = {call.args[0] for call in device.enable.call_args_list}
        self.assertLessEqual({EV_REL.REL_X, EV_REL.REL_Y, EV_KEY.BTN_LEFT, *wheel}, enabled)
        device.create_uinput_device.assert_called_once()
        # The layout's own capabilities decide whether a later layout can reuse the device.
        self.assertEqual(capabilities, wheel)
        previous = SimpleNamespace(device=output, capabilities=capabilities)
        prepared = SimpleNamespace(settings={"coactivator_names": ()}, capabilities=frozenset({EV_REL.REL_WHEEL}))
        self.assertIs(self.namespace["prepare_virtual_device"](prepared, {}, previous)[0], output)
        self.assertEqual(len(self.devices), 1)


class MultifunctionTests(unittest.TestCase):

    def ring_icons(self, value):
        queries = []
        namespace = dict(multi_app_mode_icons=["bell.svg", "scroll.svg"], METADATA_WAIT=0,
                         get_current_value=Mock(return_value=value),
                         runtime=SimpleNamespace(actions=SimpleNamespace(barrier=lambda: Mock()),
                                                 request_metadata=queries.append))
        load("request_ring_metadata", namespace)
        snapshot = SimpleNamespace(
            function_names=("Notifications", "Scroll"), function_titles=("Notifications", "Scroll"),
            profile={"Notifications": {"value_query": "dconf read /io/elementary/notifications/do-not-disturb",
                                       "icons": {"true": "on.svg", "false": "off.svg"}},
                     "Scroll": {"icon": "scroll.svg"}})
        namespace["request_ring_metadata"](snapshot)
        query, = queries
        return query()["icons"]

    def test_unknown_value_keeps_the_default_icon(self):
        # e.g. the dconf key exists only on elementary OS: the command prints nothing.
        self.assertEqual(self.ring_icons(""), ["bell.svg", "scroll.svg"])
        self.assertEqual(self.ring_icons("true"), ["on.svg", "scroll.svg"])


class CoactivatorTests(unittest.TestCase):

    SHIFT = frozenset({frozenset({EV_KEY.KEY_LEFTSHIFT, EV_KEY.KEY_RIGHTSHIFT})})

    def setUp(self):
        self.namespace = dict(display=None, keyboard="3", log=Mock(),
                              pressed_keys=frozenset({EV_KEY.KEY_RIGHTSHIFT}))
        load("are_modifier_keys_pressed", self.namespace)
        load("listen_keyboard_events", self.namespace)

    def test_no_activation_when_the_keyboard_cannot_be_read(self):
        pressed = self.namespace["are_modifier_keys_pressed"]
        self.assertTrue(pressed(self.SHIFT))
        # Opening the keyboard fails (permissions): its last keys must not count any more.
        self.namespace["open"] = Mock(side_effect=PermissionError("/dev/input/event3"))
        self.namespace["listen_keyboard_events"]()
        self.assertIsNone(self.namespace["keyboard"])
        self.assertFalse(pressed(self.SHIFT))
        self.namespace["log"].warning.assert_called_once()
        # Without a configured co-activator the icon still works.
        self.assertTrue(pressed(frozenset()))


class LayoutTests(unittest.TestCase):

    def test_layout_app_blocks_are_not_empty(self):
        # an empty app block means no DialPad action at all once that app is the active window
        for layout in (source.parent / "layouts").glob("*.py"):
            tree = ast.parse(layout.read_text())
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "app_shortcuts" for t in node.targets):
                    for key, value in zip(node.value.keys, node.value.values):
                        with self.subTest(layout=layout.name, app=ast.literal_eval(key)):
                            self.assertTrue(value.keys, "empty app block")


if __name__ == "__main__":
    unittest.main()
