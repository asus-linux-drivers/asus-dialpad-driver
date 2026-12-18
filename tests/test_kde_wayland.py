"""KDE Plasma (Wayland) fixes, run on the actual daemon functions with mocks."""
import ast
import subprocess
from pathlib import Path
import unittest
from unittest.mock import Mock
from libevdev import EV_KEY, EV_REL

source = Path(__file__).resolve().parents[1] / "dialpad.py"
functions = {node.name: node for node in ast.parse(source.read_text()).body
             if isinstance(node, ast.FunctionDef)}


def load(name, namespace):
    exec(compile(ast.Module([functions[name]], type_ignores=[]), str(source), "exec"), namespace)


class VirtualDeviceTests(unittest.TestCase):

    def test_virtual_device_advertises_pointer_capabilities(self):
        # without REL_X/REL_Y/BTN_LEFT udev tags the device ID_INPUT_KEY only and libinput drops REL_WHEEL
        device = Mock()
        namespace = dict(Device=Mock(return_value=device), touchpad_name="ASCF1A03:00 2808:0357 Touchpad",
                         app_shortcuts={}, modifiers=set(), enabled_evdev_keys=[], log=Mock(),
                         sleep=Mock(), sys=Mock(), isEvent=lambda k: hasattr(k, "type"),
                         isEventList=lambda k: isinstance(k, list), EV_REL=EV_REL, EV_KEY=EV_KEY)
        load("enable_key", namespace)
        load("initialize_virtual_device", namespace)
        namespace["initialize_virtual_device"]()

        enabled = [c.args[0] for c in device.enable.call_args_list]
        for code in (EV_REL.REL_X, EV_REL.REL_Y, EV_KEY.BTN_LEFT):
            self.assertIn(code, enabled)
        device.create_uinput_device.assert_called_once()


class KdeActiveWindowTests(unittest.TestCase):

    def namespace(self, **extra):
        namespace = dict(log=Mock(), QDBUS="/usr/bin/qdbus6", subprocess=Mock(),
                         kde_window_failure_count=0, kde_window_max_failure_count=1,
                         qdbus_failure_count=0, qdbus_max_failure_count=1,
                         kwin_tracker=None, kwin_tracker_failed=True,
                         binary_from_pid=Mock(return_value="/usr/lib64/firefox/firefox"))
        namespace.update(extra)
        load("get_active_window_info_kde_wayland", namespace)
        return namespace

    def test_uses_kwin_tracker_when_available(self):
        tracker = Mock()
        tracker.get.return_value = (4242, "Some page - Mozilla Firefox")
        namespace = self.namespace(kwin_tracker=tracker, kwin_tracker_failed=False)

        binary, title = namespace["get_active_window_info_kde_wayland"]()

        self.assertEqual(binary, "/usr/lib64/firefox/firefox")
        self.assertEqual(title, "Some page - Mozilla Firefox")
        namespace["binary_from_pid"].assert_called_once_with(4242)
        namespace["subprocess"].check_output.assert_not_called()

    def test_failed_qdbus_lookup_does_not_exhaust_touchpad_toggle_counter(self):
        # Plasma 6: org.kde.KWin.activeWindow does not exist any more
        namespace = self.namespace()
        namespace["subprocess"].check_output.side_effect = subprocess.CalledProcessError(2, "qdbus6")

        self.assertEqual(namespace["get_active_window_info_kde_wayland"](), (None, None))
        self.assertEqual(namespace["kde_window_failure_count"], 1)
        # qdbusSetTouchpadEnabled() (disabling the touchpad while using the DialPad) must keep working
        self.assertEqual(namespace["qdbus_failure_count"], 0)


class MultifunctionTests(unittest.TestCase):

    def test_unknown_value_has_no_icon_instead_of_key_error(self):
        namespace = dict(get_current_value=Mock(return_value=""))
        load("is_multifunction", namespace)
        app_config = {
            "Notifications": {
                "value": "dconf read /io/elementary/notifications/do-not-disturb",
                "icons": {"true": "on.svg", "false": "off.svg"},
            },
            "Scroll": {"icon": "scroll.svg"},
        }

        multi, titles, icons = namespace["is_multifunction"](app_config)

        self.assertTrue(multi)
        self.assertEqual(titles, ["Notifications", "Scroll"])
        self.assertEqual(icons, [None, "scroll.svg"])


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
