"""Rendering and isolated driver feedback; no sockets or hardware."""
import ast
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import shlex
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    import cairo  # noqa: F401
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon, QImage
    from PySide6.QtWidgets import QApplication
except ImportError as exc:
    raise unittest.SkipTest("The optional overlay requires PySide6 and pycairo") from exc

from dialpad_layout_editor import RingPreview
from dialpad_overlay import BOX_WIDTH, DIAL_SCALE, OverlayCanvas
from dialpad_overlay_gtk import PRELOADED, preload_command, wants_layer_shell, without_preload
from dialpad_painter import ICON_R, parse_feedback
from dialpad_gesture import scroll_acceleration_multiplier, select_dial_touch, slice_index
from dialpad_runtime import Geometry, GestureState, function_metadata, matching_action
from dialpad_skins import builtin_skins, resolve_skin, skin_payload

CENTER = BOX_WIDTH / 2


def bubble_edge(index, count):
    """A point inside a menu bubble but outside its icon, in canvas pixels."""
    angle = math.radians((index + .5) * 360 / count - 90)
    radius = (ICON_R + 18) * DIAL_SCALE
    return round(CENTER + radius * math.cos(angle)), round(CENTER + radius * math.sin(angle))


def close(color, rgba, tolerance=3):
    return all(abs(channel - round(value * 255)) <= tolerance
               for channel, value in zip((color.red(), color.green(), color.blue(), color.alpha()), rgba))


class OverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["overlay-tests"])
        # Compile only feedback functions: importing the driver opens hardware.
        driver_path = Path(__file__).resolve().parents[1] / "dialpad.py"
        functions = {
            "publish_runtime_snapshot", "request_ring_metadata", "request_action_metadata",
            "gesture_modifiers", "gesture_feedback", "center_action", "rotation_action",
            "finish_gesture", "process_touch_frame", "dial_claims", "claimed_geometry",
            "active_function", "group_feedback", "highlight_group_entry", "choose_group_entry",
        }
        tree = ast.parse(driver_path.read_text(encoding="utf-8"), filename=str(driver_path))
        cls.driver_code = compile(ast.Module(
            body=[node for node in tree.body
                  if isinstance(node, ast.FunctionDef) and node.name in functions],
            type_ignores=[],
        ), str(driver_path), "exec")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.canvas = OverlayCanvas()
        self.addCleanup(self.canvas.deleteLater)

    def image(self, payload=None):
        if payload is not None:
            self.canvas.set_feedback(payload)
        image = QImage(self.canvas.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        self.canvas.render(image)
        return image

    def assert_selection(self, selected_index, count=4):
        image = self.image()
        accent = self.canvas.skin["accent"]
        for index in range(count):
            color = image.pixelColor(*bubble_edge(index, count))
            self.assertEqual(close(color, accent), index == selected_index, f"bubble {index}")

    def assert_confirmed(self, selected_index):
        """A confirmed function shows its gauge; the selection identity is kept."""
        self.assertTrue(self.canvas.active)
        self.assertEqual(self.canvas.selected_index, selected_index)
        self.assert_selection(None)

    def driver_feedback(self, second_title=None, *, profile=None):
        if profile is None:
            profile = {
                "center": [{"trigger": "immediate"}],
                "First": {"title": "Shared"},
                "Second": {"title": second_title, "clockwise": [
                    {"trigger": "immediate", "title": "Rotation feedback"}]},
            }
        names, icons = function_metadata(profile, 4)
        snapshot = SimpleNamespace(
            prepared=SimpleNamespace(settings={}, modifiers=frozenset()), profile=profile,
            function_names=names, function_icons=icons,
            function_titles=tuple(profile[name].get("title", name) if name is not None else None
                                  for name in names),
            geometry=Geometry(0, 0, 100, 30, (200, 210, 200, 210)),
        )
        pending = []

        def queue_metadata(work):
            pending[:] = [work]

        def flush_metadata():
            self.canvas.set_feedback(pending.pop()())

        contacts = SimpleNamespace(synchronized=True, frame_complete=True, touching=True,
                                   awaiting_release=False, position=mock.Mock(return_value=(60, 60)))
        # One finger that touched down on the ring and is followed while it moves.
        contacts.touches = lambda: {1: (*contacts.position(), None, (60, 60))}
        # Nothing is queued on the action thread: values are read at once.
        drained = threading.Event()
        drained.set()
        runtime = SimpleNamespace(
            current=snapshot, gesture=GestureState(), contacts=contacts,
            request_metadata=queue_metadata, invalidate_metadata=pending.clear,
            actions=SimpleNamespace(barrier=lambda: drained),
        )
        namespace = {
            "METADATA_WAIT": 0,
            "runtime": runtime, "socket_enabled": True, "dialpad": True,
            "pressed_keys": frozenset(), "multi_app_mode_icons": [None] * 4,
            "default_treshold": 60, "socket_send_progress_above_treshold": 30,
            "send_to_socket": self.canvas.set_feedback,
            "emulate_shortcuts": lambda *args: matching_action(*args[:5]),
            "matching_action": matching_action, "select_dial_touch": select_dial_touch,
            "slice_index": slice_index, "scroll_acceleration_multiplier": scroll_acceleration_multiplier,
            "get_current_value": mock.Mock(return_value=None),
            "set_touchpad_prop_send_events": mock.Mock(), "load_all_config_values": mock.Mock(),
            "passthrough": None,
        }
        exec(self.driver_code, namespace)
        return SimpleNamespace(**namespace, flush_metadata=flush_metadata)

    def test_missing_unreadable_and_unknown_icons_fall_back_to_the_title_icon(self):
        payload = {"titles": ["Volume Preview", "Brightness", "Scroll", None]}
        expected = self.image(payload)
        broken = self.root / "broken.svg"
        broken.write_text("This is not an SVG document.", encoding="utf-8")
        for icon in (str(self.root / "missing.svg"), str(broken), "dialpad-test-icon-that-does-not-exist"):
            with self.subTest(icon=icon):
                self.assertEqual(self.image({**payload, "icons": [icon]}), expected)

    def test_local_svg_and_theme_icons_draw_in_the_bubble_and_do_not_erase_the_center(self):
        theme = self.root / "dialpad-test-theme"
        icons = theme / "16x16" / "actions"
        icons.mkdir(parents=True)
        (theme / "index.theme").write_text(
            "[Icon Theme]\nName=DialPad test\nDirectories=16x16/actions\n"
            "[16x16/actions]\nSize=16\nType=Fixed\nContext=Actions\n", encoding="utf-8")
        svg = icons / "dialpad-test-solid.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">'
                       '<rect width="16" height="16" fill="black"/></svg>', encoding="utf-8")
        self.addCleanup(QIcon.setThemeName, QIcon.themeName())
        self.addCleanup(QIcon.setThemeSearchPaths, QIcon.themeSearchPaths())
        QIcon.setThemeSearchPaths([str(self.root)])
        QIcon.setThemeName("dialpad-test-theme")
        payload = {"titles": ["First", "Second", "Third", "Fourth", "Fifth"]}
        plain = self.image({**payload, "icons": [None] * 5})
        local = self.image({**payload, "icons": [str(svg)]})
        themed = self.image({**payload, "icons": ["dialpad-test-solid"]})
        self.assertEqual(themed, local)
        angle = math.radians(36 - 90)
        x = round(CENTER + ICON_R * DIAL_SCALE * math.cos(angle))
        y = round(CENTER + ICON_R * DIAL_SCALE * math.sin(angle))
        self.assertTrue(close(local.pixelColor(x, y), self.canvas.skin["palette"]["icon"][:3] + (1,), 40),
                        "the first slice's bubble shows the icon")
        self.assertNotEqual(local.pixelColor(x, y), plain.pixelColor(x, y))
        self.assertEqual(local.pixelColor(round(CENTER), round(CENTER + 40)),
                         plain.pixelColor(round(CENTER), round(CENTER + 40)))

    def test_selected_bubbles_follow_clockwise_from_top_for_non_quadrant_counts(self):
        for count in (3, 5, 8):
            with self.subTest(count=count):
                titles = [str(index) for index in range(count)]
                self.canvas.set_feedback({"titles": titles, "title": titles[0], "selected_index": 0})
                self.assert_selection(0, count)

    def test_duplicate_and_empty_titles_do_not_determine_the_selected_sector(self):
        for title in ("Shared", ""):
            with self.subTest(title=title):
                self.canvas.set_feedback({
                    "titles": ["Shared", title, None, None],
                    "title": title, "selected_index": 1,
                })
                self.assert_selection(1)
                self.assertEqual(self.canvas.title, title)
                # Partial packets keep the ring and identity, not a label match.
                self.canvas.set_feedback({"input": "center", "value": 1, "title": "Changed"})
                self.assert_selection(1)
                self.canvas.set_feedback({"icons": [None] * 4})
                self.assert_selection(1)
                self.canvas.set_feedback({"selected_index": None, "title": None})
                self.assert_selection(None)
                self.canvas.set_feedback({"title": "Shared"})
                self.assert_selection(None)

    def test_release_hint_is_painted_only_for_a_selected_ring_function(self):
        for payload, expected_hint in (
            ({"title": "Scroll", "selected_index": None}, False),
            ({"titles": ["Volume"], "title": "Volume", "selected_index": 0}, True),
        ):
            with self.subTest(payload=payload):
                self.canvas.labels = None
                rendered = self.image(payload)
                self.canvas.labels = {"release": ""}
                self.assertEqual(self.image() != rendered, expected_hint)

    def test_driver_selection_survives_actions_metadata_and_confirmed_release(self):
        for title in ("Shared", ""):
            with self.subTest(title=title):
                driver = self.driver_feedback(title)
                driver.publish_runtime_snapshot(driver.runtime.current)
                driver.flush_metadata()
                driver.process_touch_frame(1)
                self.assert_selection(1)
                self.assertEqual(self.canvas.title, title)

                driver.runtime.contacts.position.return_value = (0, 0)
                driver.process_touch_frame(2)
                self.assert_confirmed(1)
                driver.flush_metadata()
                self.assert_confirmed(1)
                self.assertEqual(self.canvas.title, title)

                driver.runtime.contacts.position.return_value = (60, 60)
                driver.process_touch_frame(3)
                self.assert_confirmed(1)
                driver.runtime.contacts.position.return_value = (-60, 60)
                driver.process_touch_frame(4)
                self.assert_confirmed(1)
                driver.flush_metadata()
                self.assert_confirmed(1)
                self.assertEqual(self.canvas.title, "Rotation feedback")

                driver.runtime.contacts.touching = False
                driver.process_touch_frame(5)
                self.assert_confirmed(1)
                # A committed profile resets the gesture before publication.
                driver.runtime.gesture.reset()
                driver.publish_runtime_snapshot(driver.runtime.current)
                self.assert_selection(None)
                driver.flush_metadata()
                self.assert_selection(None)

    def test_driver_unconfirmed_release_and_cancellation_clear_selection(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                driver = self.driver_feedback("Shared")
                driver.publish_runtime_snapshot(driver.runtime.current)
                driver.process_touch_frame(1)
                self.assert_selection(1)
                if cancelled:
                    # Even a confirmed function and pending metadata are reset.
                    driver.runtime.contacts.position.return_value = (0, 0)
                    driver.process_touch_frame(2)
                    self.assert_confirmed(1)
                driver.finish_gesture(3, cancelled=cancelled)
                self.assert_selection(None)
                driver.flush_metadata()
                self.assert_selection(None)

    def test_datagrams_are_whole_json_objects_with_nested_lists(self):
        payload = {"titles": [f"Function with a long name {index}" for index in range(40)], "selected_index": 3,
                   "group": {"title": "Media", "items": ["Volume", "Seek"], "icons": [None, None], "index": -1}}
        datagram = (json.dumps(payload) + "\n").encode()
        self.assertGreater(len(datagram), 1024, "longer than the old 1024-byte read")
        self.assertEqual(parse_feedback(datagram), payload)
        self.assertIsNone(parse_feedback(b'{"title": "cut'))
        self.assertIsNone(parse_feedback(b"[1, 2]"))

    def test_group_list_widens_the_window_and_appearance_changes_the_skin(self):
        canvas = OverlayCanvas(show_list=True)
        self.addCleanup(canvas.deleteLater)
        canvas.set_feedback({"titles": ["Media", "Zoom"], "selected_index": 0, "title": "Volume",
                             "group": {"title": "Media", "items": ["Volume", "Seek"], "icons": [], "index": 0}})
        self.assertGreater(canvas.width(), BOX_WIDTH)
        canvas.set_feedback({"group": None, "title": None})
        self.assertEqual(canvas.width(), BOX_WIDTH)
        classic = resolve_skin(builtin_skins(), "classic")
        canvas.set_feedback({"appearance": {"skin": skin_payload(classic), "position": "top", "scale": 1}})
        self.assertEqual(canvas.skin, classic)
        # A packet without appearance keeps the skin.
        canvas.set_feedback({"title": "Zoom"})
        self.assertEqual(canvas.skin["menu"], "segments")

    def test_layer_shell_is_tried_on_wayland_except_gnome_and_preloaded_once(self):
        self.assertTrue(wants_layer_shell({"WAYLAND_DISPLAY": "wayland-1", "XDG_CURRENT_DESKTOP": "niri"}))
        self.assertFalse(wants_layer_shell({"WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}))
        self.assertFalse(wants_layer_shell({"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "KDE"}))
        self.assertFalse(wants_layer_shell({"WAYLAND_DISPLAY": "wayland-1", "DIALPAD_OVERLAY": "qt"}))
        argv, environment = preload_command({"LD_PRELOAD": "libother.so"}, "libgtk4-layer-shell.so.0", ["ui"])
        self.assertEqual(environment["LD_PRELOAD"], "libgtk4-layer-shell.so.0 libother.so")
        self.assertIsNone(preload_command(environment, "libgtk4-layer-shell.so.0", argv), "never twice")
        self.assertIsNone(preload_command({}, None, ["ui"]), "nothing to preload")
        restored = without_preload(environment)
        self.assertEqual(restored["LD_PRELOAD"], "libother.so")
        self.assertNotIn(PRELOADED, restored)

    def test_single_function_center_value_after_lift_does_not_mark_it_pressed(self):
        driver = self.driver_feedback(profile={"center": [
            {"trigger": "release", "title": "Volume", "value_query": "read-volume", "unit": "%"}]})
        driver.get_current_value.side_effect = lambda entry: "42" if entry.get("value_query") else None
        driver.publish_runtime_snapshot(driver.runtime.current)
        driver.runtime.contacts.position.return_value = (0, 0)
        driver.process_touch_frame(1)
        self.assertTrue(self.canvas.center_pressed)
        driver.runtime.contacts.touching = False
        driver.process_touch_frame(2)
        driver.flush_metadata()
        self.assertFalse(self.canvas.center_pressed)
        self.assertEqual((self.canvas.title, self.canvas.value, self.canvas.unit), ("Volume", "42", "%"))

    def test_center_feedback_preserves_numeric_value_but_clears_gesture_progress(self):
        self.canvas.set_feedback({"value": "42", "unit": "%", "value_show_only_progress": False})
        self.canvas.set_feedback({"input": "center", "value": True})
        self.assertEqual((self.canvas.value, self.canvas.unit), ("42", "%"))
        self.assertTrue(self.canvas.center_pressed)
        self.canvas.set_feedback({"value": 75, "value_angle_start": 90, "value_show_only_progress": True})
        self.canvas.set_feedback({"input": "center", "value": True})
        self.assertIsNone(self.canvas.value)
        self.assertIsNone(self.canvas.value_angle_start)
        self.assertIsNone(self.canvas.unit)

    def test_preview_never_executes_queries_or_commands_and_preserves_empty_titles(self):
        marker = self.root / "must-not-be-created"
        command = "touch " + shlex.quote(str(marker))
        profile = {
            "center": [{"command": command}],
            "Volume": {"title": "", "command": command, "value": command,
                       "icons": {"true": str(self.root / "conditional.svg")}},
            "Scroll": {"title": "Scroll preview", "icon": str(self.root / "missing.svg")},
        }
        original = deepcopy(profile)
        with mock.patch("socket.socket", side_effect=AssertionError("Preview attempted socket access")):
            preview = RingPreview()
            self.addCleanup(preview.deleteLater)
            preview.canvas.set_feedback({"titles": ["Old", "Old"], "selected_index": 1})
            preview.set_profile(profile, 4)
            image = preview.canvas.grab().toImage()
        self.assertFalse(marker.exists())
        self.assertEqual(profile, original)
        self.assertEqual(preview.canvas.titles, ["", "Scroll preview", None, None])
        self.assertEqual(preview.canvas.icons, [None, str(self.root / "missing.svg"), None, None])
        self.assertIsNone(preview.canvas.value)
        self.assertEqual(image.pixelColor(2, 2), preview.canvas.background)


if __name__ == "__main__":
    unittest.main()
