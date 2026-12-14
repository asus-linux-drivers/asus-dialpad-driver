"""Manager features ported from Turnpad: macros, capture, groups, contexts,
presets, AI import, skins, setup and calibration (Qt dependency is optional)."""

from copy import deepcopy
import configparser
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMessageBox
except ImportError as exc:
    raise unittest.SkipTest("The optional manager requires PySide6") from exc

from dialpad_capture import IDLE_STOP_SECONDS
from dialpad_layout import discover_layouts, normalize_document, save_layout
from dialpad_layout_editor import (
    ActionDialog, KeyCaptureDialog, MacroRecorderDialog, parse_step, step_text,
)
from dialpad_layout_manager import LayoutManagerWindow
from dialpad_manager_dialogs import AiImportDialog, CalibrationDialog, SetupWizard, SkinEditorDialog
from dialpad_skins import load_skins


def document():
    return {
        "schema_version": 1,
        "geometry": {"top_right_icon_width": 10, "top_right_icon_height": 10, "circle_diameter": 80,
                     "center_button_diameter": 20, "circle_center_x": 50, "circle_center_y": 50},
        "app_shortcuts": {"blender": {"Zoom": {"clockwise": [{"key": "KEY_EQUAL"}]}},
                          "none": {"center": [{"key": "KEY_MUTE"}]}},
    }


class FakeReader:
    """KeyboardReader's interface over a pipe whose readability wakes Qt."""

    def __init__(self, error=None):
        self.error = error
        self.queue = []
        self.closed = False
        self.read_fd, self.write_fd = os.pipe()

    def open(self):
        if self.error:
            raise self.error
        return 1

    def fds(self):
        return [] if self.closed else [self.read_fd]

    def read(self, fd):
        events, self.queue = self.queue, []
        return events

    def close(self):
        if not self.closed:
            self.closed = True
            os.close(self.read_fd)
            os.close(self.write_fd)


def accepted(**attributes):
    """A stand-in for a modal dialog the user accepted with ``attributes``."""
    return lambda *args, **kwargs: types.SimpleNamespace(exec=lambda: QDialog.DialogCode.Accepted, **attributes)


class QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["manager-feature-tests"])

    def dispose(self, widget):
        self.addCleanup(widget.deleteLater)
        return widget


class ActionEditorTests(QtCase):
    def test_unchanged_macro_and_modifier_alternatives_round_trip(self):
        original = {"steps": [{"key": ["KEY_LEFTCTRL", "KEY_C"]}, {"wait": 0.25}, {"command": "printf x"},
                              {"key": ["REL_WHEEL", "REL_WHEEL_HI_RES"], "value": [1, 120]}],
                    "modifier": ["KEY_LEFTCTRL", "KEY_RIGHTCTRL"], "trigger": "release", "title": "Copy"}
        dialog = self.dispose(ActionDialog(original))
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.result_value, original)

    def test_steps_table_edits_become_validated_macro_steps(self):
        dialog = self.dispose(ActionDialog({"key": "KEY_A", "command": "kept-out"}))
        dialog.kind.setCurrentIndex(dialog.kind.findData("macro"))
        dialog.set_events(["KEY_LEFTALT", "KEY_TAB"])
        dialog.add_events_step()
        self.assertEqual(dialog.events.rowCount(), 0)
        dialog.add_step({"wait": 0.2}, edited=True)
        dialog.add_step({"command": "notify-send hi"}, edited=True)
        dialog.move_step(-1)
        dialog.modifier.setCurrentText("KEY_LEFTSHIFT, KEY_RIGHTSHIFT")
        dialog.accept()
        self.assertEqual(dialog.result_value, {
            "steps": [{"key": ["KEY_LEFTALT", "KEY_TAB"]}, {"command": "notify-send hi"}, {"wait": 0.2}],
            "modifier": ["KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"]})
        dialog.steps.item(2, 1).setText("long")
        dialog.accept()
        self.assertIn("3", dialog.error.text())

    def test_step_text_and_parse_step_are_inverse(self):
        for step in ({"key": "KEY_A"}, {"key": ["KEY_LEFTCTRL", "KEY_V"]}, {"wait": 1.5},
                     {"command": "echo 'a + b'"}, {"key": ["REL_WHEEL", "REL_WHEEL_HI_RES"], "value": [-1, -120]}):
            with self.subTest(step=step):
                self.assertEqual(parse_step(*step_text(step)), step)
        with self.assertRaises(ValueError):
            parse_step("key", " + ")

    def test_capture_uses_the_first_shortcut_and_closes_the_keyboards(self):
        reader = FakeReader()
        dialog = self.dispose(KeyCaptureDialog(reader))
        reader.queue = [("KEY_LEFTCTRL", 1, 0.0), ("KEY_S", 1, 0.1), ("KEY_Q", 1, 0.2)]
        dialog.feed.readable(reader.read_fd)
        self.assertEqual(dialog.keys, ["KEY_LEFTCTRL", "KEY_S"])
        self.assertTrue(dialog.use.isEnabled())
        dialog.accept()
        self.assertTrue(reader.closed)

    def test_capture_explains_unreadable_keyboards(self):
        dialog = self.dispose(KeyCaptureDialog(FakeReader(PermissionError("event3: permission denied"))))
        self.assertIn("permission denied", dialog.note.text())
        self.assertFalse(dialog.use.isEnabled())

    def test_recorder_counts_down_records_until_idle_and_offers_steps(self):
        reader = FakeReader()
        dialog = self.dispose(MacroRecorderDialog(reader, existing=2))
        dialog.on_event("KEY_A", 1, 0.0)
        self.assertEqual(dialog.events, [])
        for second in range(4):
            dialog.tick(100.0 + second)
        self.assertEqual(dialog.state, "recording")
        for event in (("KEY_LEFTCTRL", 1, 5.0), ("KEY_Z", 1, 5.1), ("KEY_Z", 0, 5.2), ("KEY_LEFTCTRL", 0, 5.3)):
            dialog.on_event(*event)
        dialog.tick(dialog.last_key + IDLE_STOP_SECONDS + 0.5)
        self.assertEqual(dialog.state, "stopped")
        self.assertTrue(dialog.append_button.isVisibleTo(dialog))
        dialog.finish(False)
        self.assertEqual((dialog.steps, dialog.replace), ([{"key": ["KEY_LEFTCTRL", "KEY_Z"]}], False))
        self.assertTrue(reader.closed)


class ManagerFeatureTests(QtCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name) / "config"
        (self.config / "layouts").mkdir(parents=True)
        self.install = Path(temporary.name) / "install"
        (self.install / "layouts").mkdir(parents=True)
        save_layout(self.config / "layouts" / "first.json", normalize_document(document()))
        self.window = self.dispose(LayoutManagerWindow(self.config, self.install, offline=True))
        self.addCleanup(self.window.timer.stop)

    def select_rule(self, name):
        names = list(self.window.draft.document["app_shortcuts"])
        self.window.app_list.setCurrentRow(names.index(name))

    def test_offline_manager_disables_driver_controls_capture_and_setup(self):
        for widget in (self.window.toggle_button, self.window.calibrate_button, self.window.setup_button):
            self.assertFalse(widget.isEnabled())
        self.assertIsNone(self.window._keyboard_reader())
        self.assertFalse(self.window.needs_setup())

    def test_library_group_upgrades_schema_and_its_items_take_actions(self):
        with mock.patch("dialpad_layout_manager.function_library_dialog",
                        accepted(selected=lambda: "clipboard")):
            self.window.add_library_function()
        draft = self.window.draft.document
        self.assertEqual(draft["schema_version"], 2)
        normalize_document(draft)
        group = draft["app_shortcuts"]["blender"]["Clipboard"]
        self.assertEqual(list(group["items"])[:2], ["Copy", "Cut"])
        self.assertIs(self.window._target(), group["items"]["Copy"])
        with mock.patch.object(self.window, "_ask_name", return_value="Duplicate"):
            self.window.add_group_item()
        self.assertIs(self.window._target(), group["items"]["Duplicate"])
        self.window.move_group_item(-1)
        self.assertEqual(list(group["items"])[-2:], ["Duplicate", "Undo / Redo"])
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.window.remove_group_item()
        self.assertNotIn("Duplicate", group["items"])

    def test_context_profiles_are_edited_and_follow_rule_rename_and_removal(self):
        self.select_rule("blender")
        with mock.patch("dialpad_layout_manager.ContextDialog",
                        accepted(value=lambda: ("Sculpt", "Sculpt Mode|Edit Mode"))):
            self.window.add_context()
        draft = self.window.draft.document
        self.assertEqual(self.window._profile_path(), ("contexts", "blender", 0, "profile"))
        with mock.patch.object(self.window, "_ask_name", return_value="Brush"):
            self.window.add_function()
        self.assertEqual(draft["contexts"]["blender"][0], {"name": "Sculpt", "title": "Sculpt Mode|Edit Mode",
                                                            "profile": {"Brush": {}}})
        self.assertNotIn("Brush", draft["app_shortcuts"]["blender"])
        self.assertEqual(draft["schema_version"], 2)
        normalize_document(draft)
        with mock.patch.object(self.window, "_ask_name", return_value="blender4"):
            self.window.rename_rule()
        self.assertEqual(list(draft["contexts"]), ["blender4"])
        normalize_document(draft)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.window.remove_rule()
        self.assertNotIn("contexts", draft)
        normalize_document(draft)

    def test_typed_rule_names_are_lowercase_and_case_only_duplicates_are_refused(self):
        with mock.patch("dialpad_layout_manager.QInputDialog.getText",
                        side_effect=[("Firefox", True), ("Code", True), ("CODE", True), ("Blender", True)]), \
                mock.patch.object(self.window, "_error") as error:
            self.window.add_rule()
            self.assertEqual(self.window._rule_name(), "firefox")
            self.assertIn("firefox", self.window.draft.document["app_shortcuts"])
            self.window.rename_rule()
            expected = ["blender", "none", "code"]
            self.assertEqual(list(self.window.draft.document["app_shortcuts"]), expected)
            self.assertEqual(self.window._rule_name(), "code")
            error.assert_not_called()
            self.window.add_rule()
            error.assert_called_once()
            error.reset_mock()
            self.window.rename_rule()
            error.assert_called_once()
            self.assertEqual(list(self.window.draft.document["app_shortcuts"]), expected)

    def test_packs_and_installed_applications_add_rules(self):
        with mock.patch("dialpad_layout_manager.pack_dialog", accepted(selected=lambda: "krita")):
            self.window.apply_pack()
        draft = self.window.draft.document
        self.assertIn("Brush size", draft["app_shortcuts"]["krita"])
        self.assertEqual(self.window._rule_name(), "krita")
        with mock.patch("dialpad_layout_manager.pack_dialog", accepted(selected=lambda: "blender")), \
                mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.window.apply_pack()
        self.assertIn("View", draft["app_shortcuts"]["blender"])
        self.assertEqual(list(draft["app_shortcuts"])[:2], ["blender", "none"])
        with mock.patch("dialpad_layout_manager.installed_applications", return_value=[]), \
                mock.patch("dialpad_layout_manager.AppPickerDialog", accepted(value=lambda: "inkscape")):
            self.window.add_installed_rule()
        self.assertEqual(draft["app_shortcuts"]["inkscape"], {})
        normalize_document(draft)

    def test_ai_reply_needs_command_review_and_keeps_geometry(self):
        current = self.window.draft.document
        reply = deepcopy(current)
        reply["geometry"]["circle_diameter"] = 999
        reply["app_shortcuts"]["krita"] = {"Notify": {"command": "notify-send from-ai"}}
        dialog = self.dispose(AiImportDialog(current))
        dialog.reply.setPlainText("Sure:\n```json\n" + json.dumps(reply) + "\n```")
        self.assertTrue(dialog.check())
        ok = dialog.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.assertEqual(dialog.commands.count(), 1)
        self.assertIn("notify-send from-ai", dialog.commands.item(0).text())
        self.assertFalse(ok.isEnabled())
        dialog.trust.setChecked(True)
        self.assertTrue(ok.isEnabled())
        self.assertEqual(dialog.document["geometry"], current["geometry"])
        imported = dialog.document
        dialog.reply.setPlainText('{"schema_version": 1, "app_shortcuts": {}}')
        self.assertFalse(ok.isEnabled())
        self.assertFalse(dialog.check())
        with mock.patch("dialpad_layout_manager.AiImportDialog", accepted(document=imported)):
            self.window.ai_import()
        self.assertEqual(self.window.draft.document, imported)
        self.assertIn("krita", [self.window.app_list.item(row).text() for row in range(self.window.app_list.count())])
        self.assertTrue(self.window.draft.dirty)


class FakeAdapter:
    def __init__(self, status=None, suggestion=None, documents=None):
        self.calls = []
        self.status = status
        self.suggestion = suggestion
        self.documents = documents or {}

    def update_config(self, config_dir, patch):
        self.calls.append(("update_config", patch))

    def load_layout(self, identifier, config_dir, install_dir=None):
        return types.SimpleNamespace(layout=types.SimpleNamespace(document=self.documents[identifier]),
                                     revision="rev-" + identifier)

    def activate_layout(self, config_dir, identifier, install_dir=None, *, expected_revision=None):
        self.calls.append(("activate_layout", identifier, expected_revision))

    def read_layout_suggestion(self, install_dir):
        return self.suggestion

    def get_status(self, config_dir, *, timeout=0.5):
        if self.status is None:
            raise FileNotFoundError("no driver")
        return self.status

    def send_control(self, config_dir, operation, *, timeout=0.5):
        self.calls.append(("send_control", operation))
        return {}

    def save_calibration(self, config_dir, base, geometry, destination=None, install_dir=None):
        self.calls.append(("save_calibration", base, geometry))
        return types.SimpleNamespace(source=types.SimpleNamespace(identifier=base), revision="f" * 64)


class DriverDialogTests(QtCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name)
        (self.config / "layouts").mkdir()
        self.configuration = configparser.ConfigParser(interpolation=None)
        self.configuration.read_dict({"main": {"skin": "glass", "overlay_position": "top", "overlay_scale": "1.5"}})

    def test_skin_editor_duplicates_edits_and_uses_a_user_skin(self):
        adapter = FakeAdapter()
        dialog = self.dispose(SkinEditorDialog(self.config, adapter, self.configuration))
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.duplicate()
        skin_id = dialog.skin_id()
        self.assertTrue((self.config / "skins" / f"{skin_id}.json").exists())
        dialog.colors["accent"] = (1.0, 0.0, 0.0, 1.0)
        dialog.menu.setCurrentIndex(dialog.menu.findData("segments"))
        dialog.use()
        saved = load_skins(self.config)[skin_id]
        self.assertEqual((saved["accent"], saved["menu"]), ("#ff0000", "segments"))
        self.assertEqual(adapter.calls, [("update_config", {"skin": skin_id, "overlay_position": "top",
                                                            "overlay_scale": 1.5})])
        self.assertEqual(dialog.canvas.skin["menu"], "segments")

    def test_custom_outline_and_background_picture_are_edited_and_saved(self):
        dialog = self.dispose(SkinEditorDialog(self.config, FakeAdapter(), self.configuration))
        dialog.duplicate()
        skin_id = dialog.skin_id()
        self.assertTrue(dialog.outline_group.isHidden())
        dialog.shape.setCurrentIndex(dialog.shape.findData("custom"))
        self.assertFalse(dialog.outline_group.isHidden())
        self.assertTrue(dialog.canvas.editing)
        self.assertEqual(dialog.outline["points"], [1.0, 1.41] * 4)
        cx, cy, radius = dialog.canvas.frame()
        dialog.canvas.drag_to(1, QPointF(cx + radius * 0.6, cy - radius * 0.6))
        self.assertEqual(dialog.outline["points"][1], 0.85)
        self.assertEqual(dialog.outline["points"][7], 0.85, "mirrored")
        dialog.point_count.setValue(6)
        self.assertEqual(len(dialog.outline["points"]), 6)
        picture = self.config / "Photo One.jpg"
        image = QImage(1600, 1000, QImage.Format.Format_RGB32)
        image.fill(QColor("#336699"))
        self.assertTrue(image.save(str(picture)))
        self.assertTrue(dialog.set_picture(picture))
        dialog.opacity.setValue(0.4)
        unused = dialog.background["image"]
        self.assertTrue(dialog.set_picture(picture))
        dialog.save()
        saved = load_skins(self.config)[skin_id]
        self.assertEqual(saved["shape"], "custom")
        self.assertEqual(len(saved["outline"]["points"]), 6)
        self.assertEqual(saved["background"], {"image": "photo-one-2.png", "opacity": 0.4})
        stored = QImage(str(self.config / "skins" / "photo-one-2.png"))
        self.assertEqual((stored.width(), stored.height()), (1152, 720))
        self.assertEqual(dialog.canvas.skin["shape"], "custom")
        self.assertTrue(dialog.canvas.skin["background"]["path"].endswith("photo-one-2.png"))
        dialog.reject()
        self.assertEqual(unused, "photo-one.png")
        self.assertEqual(sorted(path.name for path in (self.config / "skins").glob("*.png")), ["photo-one-2.png"])

    def test_unreadable_pictures_are_reported(self):
        dialog = self.dispose(SkinEditorDialog(self.config, FakeAdapter(), self.configuration))
        dialog.duplicate()
        broken = self.config / "broken.png"
        broken.write_bytes(b"not a picture")
        with mock.patch.object(QMessageBox, "warning") as warning:
            self.assertFalse(dialog.set_picture(broken))
        warning.assert_called_once()
        self.assertIsNone(dialog.background)

    def test_setup_wizard_shows_layout_commands_before_requesting_it(self):
        for name in ("first", "second"):
            save_layout(self.config / "layouts" / f"{name}.json", normalize_document(document()))
        sources = discover_layouts(self.config, self.config)
        commands = document()
        commands["app_shortcuts"]["none"]["Volume"] = {"command": "pactl set-sink-mute @DEFAULT_SINK@ toggle"}
        adapter = FakeAdapter(suggestion="second", documents={"second": commands})
        wizard = self.dispose(SetupWizard(self.config, self.config, adapter, sources, self.configuration))
        self.assertEqual(wizard.selected_layout(), "second")
        wizard.skin.setCurrentIndex(wizard.skin.findData("frost"))
        with mock.patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Cancel) as shown:
            wizard.accept()
        shown.assert_called_once()
        self.assertEqual(adapter.calls, [])
        with mock.patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            wizard.accept()
        self.assertEqual(adapter.calls, [("activate_layout", "second", "rev-second"), ("update_config", {
            "skin": "frost", "overlay_position": "top", "overlay_scale": 1.5})])

    def test_calibration_dialog_starts_shows_progress_and_saves_the_result(self):
        adapter = FakeAdapter({"instance_id": "a", "applied": {"identifier": "first"}})
        dialog = self.dispose(CalibrationDialog(self.config, self.config, adapter, poll_interval=60000))
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.start()
        adapter.status["calibration"] = {"active": True, "step": "ring", "step_index": 0, "steps": 2,
                                         "points": 12, "message": "trace_ring", "error": "partial", "result": None}
        dialog.poll()
        self.assertIn("1", dialog.step.text())
        self.assertTrue(dialog.cancel_button.isEnabled())
        result = {"circle_center_x": 1, "circle_center_y": 2, "circle_diameter": 30, "center_button_diameter": 8}
        adapter.status["calibration"] = {"active": False, "message": "finished", "done": True, "error": "",
                                         "result": result}
        dialog.poll()
        dialog.save()
        self.assertEqual(adapter.calls, [("send_control", "calibrate-start"), ("save_calibration", "first", result)])
        self.assertFalse(dialog.save_button.isEnabled())

    def test_closing_an_active_calibration_cancels_it(self):
        adapter = FakeAdapter({"instance_id": "a", "calibration": {"active": True, "message": "trace_center"}})
        dialog = self.dispose(CalibrationDialog(self.config, self.config, adapter, poll_interval=60000))
        dialog.reject()
        self.assertEqual(adapter.calls, [("send_control", "calibrate-cancel")])


if __name__ == "__main__":
    unittest.main()
