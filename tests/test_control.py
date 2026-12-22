"""Driver control requests and guided calibration through the driver's own functions."""
import ast
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from dialpad_gesture import MT_TOOL_PALM, CalibrationSession
from dialpad_runtime import ContactState, Geometry

SOURCE = Path(__file__).resolve().parents[1] / "dialpad.py"
DRIVER = compile(ast.Module(body=[
    node for node in ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE)).body
    if isinstance(node, ast.FunctionDef) and node.name in {
        "calibrating", "publish_calibration", "start_calibration", "end_calibration",
        "calibration_frame", "touch_frame", "handle_control", "control_request", "owns_contact",
        "dial_claims", "claimed_geometry", "update_touchpad_owner",
    }], type_ignores=[]), str(SOURCE), "exec")

# The printed ring the user traces, in touchpad units.
RING = (586, 573, 459)
CENTER = (590, 570, 182)


def trace(cx, cy, radius, *, degrees=340, count=80, jitter=4.0):
    """A hand-drawn circle: uneven radius and a gap where the finger lifts."""
    points = []
    for index in range(count):
        angle = math.radians(20 + degrees * index / (count - 1))
        wobble = jitter * math.sin(7 * angle) + jitter / 2 * math.cos(3 * angle)
        points.append((round(cx + (radius + wobble) * math.cos(angle)),
                       round(cy + (radius + wobble) * math.sin(angle))))
    return points


class DriverCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.contacts = ContactState()
        self.contacts.synchronized = True
        self.now = 0.0
        self.tracking_id = 0
        self.namespace = {
            "runtime": SimpleNamespace(
                contacts=self.contacts, gesture=SimpleNamespace(active=False),
                current=SimpleNamespace(geometry=Geometry(*RING[:2], RING[2], CENTER[2], (4395, 4645, 0, 250))),
                submit=mock.Mock(), request=mock.Mock(return_value=7)),
            "calibration": None, "calibration_status": None, "dialpad": False, "passthrough": None,
            "CalibrationSession": CalibrationSession, "MT_TOOL_PALM": MT_TOOL_PALM,
            "finish_gesture": mock.Mock(), "process_touch_frame": mock.Mock(), "log": mock.Mock(),
            "toggle_top_right_icon": mock.Mock(), "activate_dialpad": mock.Mock(),
            "deactivate_dialpad": mock.Mock(),
        }
        exec(DRIVER, self.namespace)

    def frame(self, *events):
        self.now += 0.01
        for name, value in events:
            self.contacts.feed(name, value)
        self.contacts.feed("SYN_REPORT", 0)
        self.namespace["touch_frame"](self.now)

    def stroke(self, points, *, palm=None):
        self.tracking_id += 1
        x, y = points[0]
        self.frame(("ABS_MT_SLOT", 0), ("ABS_MT_TRACKING_ID", self.tracking_id),
                   ("ABS_MT_POSITION_X", x), ("ABS_MT_POSITION_Y", y), ("BTN_TOUCH", 1))
        if palm is not None:
            # A resting palm in another slot is never part of the stroke.
            self.frame(("ABS_MT_SLOT", 1), ("ABS_MT_TRACKING_ID", 900), ("ABS_MT_TOOL_TYPE", MT_TOOL_PALM),
                       ("ABS_MT_POSITION_X", palm[0]), ("ABS_MT_POSITION_Y", palm[1]), ("ABS_MT_SLOT", 0))
        for x, y in points[1:]:
            self.frame(("ABS_MT_POSITION_X", x), ("ABS_MT_POSITION_Y", y))
        if palm is not None:
            self.frame(("ABS_MT_SLOT", 1), ("ABS_MT_TRACKING_ID", -1), ("ABS_MT_SLOT", 0))
        self.frame(("ABS_MT_TRACKING_ID", -1), ("BTN_TOUCH", 0))

    def status(self):
        return self.namespace["calibration_status"]

    def test_replayed_traces_measure_the_ring_and_centre(self):
        self.namespace["handle_control"]("calibrate-start", self.now)
        self.assertTrue(self.namespace["owns_contact"](4000, 2800), "no touch moves the pointer while calibrating")
        self.stroke(trace(*RING)[:10])
        self.assertEqual((self.status()["step"], self.status()["error"]), ("ring", "too_short"))
        self.stroke(trace(*RING), palm=(4000, 2800))
        self.assertEqual((self.status()["step"], self.status()["error"]), ("center", ""))
        self.stroke(trace(*CENTER))
        result = self.status()["result"]
        self.assertTrue(self.status()["done"])
        self.assertLessEqual(abs(result["circle_center_x"] - RING[0]), 2)
        self.assertLessEqual(abs(result["circle_center_y"] - RING[1]), 2)
        # The dial reaches past the traced edge by the hand's wobble (up to 6 units here).
        self.assertGreaterEqual(result["circle_diameter"], 2 * RING[2] + 8)
        self.assertLessEqual(result["circle_diameter"], 2 * RING[2] + 16)
        self.assertLessEqual(abs(result["center_button_diameter"] - 2 * CENTER[2]), 4)
        self.namespace["process_touch_frame"].assert_not_called()
        # Finished: touches are gestures again.
        self.stroke([(RING[0], RING[1] - 300)])
        self.namespace["process_touch_frame"].assert_called()

    def test_cancel_and_timeout_end_calibration_without_a_gesture(self):
        self.namespace["handle_control"]("calibrate-start", self.now)
        self.frame(("ABS_MT_SLOT", 0), ("ABS_MT_TRACKING_ID", 1), ("ABS_MT_POSITION_X", 600),
                   ("ABS_MT_POSITION_Y", 200), ("BTN_TOUCH", 1))
        self.namespace["handle_control"]("calibrate-cancel", self.now)
        self.assertEqual((self.status()["cancelled"], self.status()["error"]), (True, "cancelled"))
        self.assertTrue(self.contacts.awaiting_release, "the finger still down is nobody's gesture")
        self.namespace["handle_control"]("calibrate-start", self.now)
        self.now += CalibrationSession.TIMEOUT_SECONDS + 1
        self.namespace["touch_frame"](self.now)
        self.assertEqual(self.status()["error"], "timeout")
        self.assertFalse(self.namespace["calibrating"]())

    def test_requests_are_queued_for_the_touchpad_thread_except_reload(self):
        runtime = self.namespace["runtime"]
        self.assertEqual(self.namespace["control_request"]("toggle"), {"accepted": True})
        runtime.submit.assert_called_once_with("control", "toggle")
        self.assertEqual(self.namespace["control_request"]("reload"), {"accepted": True, "generation": 7})
        self.namespace["handle_control"]("enable", self.now)
        self.namespace["activate_dialpad"].assert_called_once_with()
        self.namespace["handle_control"]("disable", self.now)
        self.namespace["deactivate_dialpad"].assert_not_called()  # It is already off.


ACTIVATION = compile(ast.Module(body=[
    node for node in ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE)).body
    if isinstance(node, ast.FunctionDef) and node.name in {
        "handle_control", "activate_dialpad", "deactivate_dialpad", "deactivate_after_inactivity",
        "load_all_config_values", "publish_runtime_snapshot",
    }], type_ignores=[]), str(SOURCE), "exec")


class ActivationTests(unittest.TestCase):
    """Turning the DialPad on or off from settings or a control request."""

    def setUp(self):
        self.now = 10_000.0
        self.namespace = {
            "time": lambda: self.now, "dialpad": False, "disable_due_inactivity_time": 120,
            "applied_enabled": None,
            # The last touch was long ago: the user worked with the keyboard and mouse.
            "last_event_time": self.now - 600,
            "runtime": SimpleNamespace(contacts=SimpleNamespace(idle=True), current=None),
            "send_value_to_touchpad": mock.Mock(), "config_set": mock.Mock(), "CONFIG_ENABLED": "enabled",
            "socket_enabled": False, "multi_app_mode": False, "send_to_socket": mock.Mock(),
            "toggle_top_right_icon": mock.Mock(), "start_calibration": mock.Mock(),
            "end_calibration": mock.Mock(),
        }
        exec(ACTIVATION, self.namespace)

    def test_control_enable_starts_the_inactivity_period_instead_of_ending_at_once(self):
        self.namespace["handle_control"]("enable", self.now)
        self.namespace["deactivate_after_inactivity"](self.now + 0.1)
        self.assertTrue(self.namespace["dialpad"], "enabled without a touch must stay on")
        self.namespace["deactivate_after_inactivity"](self.now + 119)
        self.assertTrue(self.namespace["dialpad"])
        self.namespace["deactivate_after_inactivity"](self.now + 121)
        self.assertFalse(self.namespace["dialpad"], "and still switches off after the inactivity time")

    def test_context_publish_preserves_control_toggle_until_enabled_changes(self):
        settings = {
            "enabled": True, "disable_time": 120, "touchpad_disables": True,
            "activation_time": 1, "slices": 4, "threshold": 90, "suppress": False,
            "coactivator_names": (), "socket": False, "progress_threshold": 120,
        }

        def publish(name, values):
            self.namespace["publish_runtime_snapshot"](SimpleNamespace(
                prepared=SimpleNamespace(settings=values), function_names=(name,),
                function_titles=(name,), function_icons=(None,)))

        publish("Volume", settings)
        self.assertTrue(self.namespace["dialpad"], "startup applies enabled")
        self.namespace["handle_control"]("disable", self.now)
        hardware = self.namespace["send_value_to_touchpad"]
        hardware.reset_mock()
        # A window switch can publish the old prepared settings while a reload is pending or rejected.
        publish("Zoom", settings)
        self.assertFalse(self.namespace["dialpad"])
        publish("Zoom", {**settings, "enabled": False})
        hardware.assert_not_called()  # The accepted setting already matches the live state.
        publish("Zoom", settings)
        self.assertTrue(self.namespace["dialpad"], "a later change of the setting takes effect")
        self.namespace["config_set"].assert_called_once_with("enabled", False)


if __name__ == "__main__":
    unittest.main()
