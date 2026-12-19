"""Gesture maths, finger selection and calibration (ported from Turnpad), plus the
driver's use of them through AST-extracted functions (no hardware import)."""

import ast
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from dialpad_gesture import (
    MT_TOOL_PALM, CalibrationSession, RotationTracker, angular_coverage, fit_circle,
    scroll_acceleration_multiplier, select_dial_touch, slice_index, touch_angle,
)
from dialpad_runtime import ContactState, Geometry, GestureState, matching_action

SOURCE = Path(__file__).resolve().parents[1] / "dialpad.py"
DRIVER = compile(ast.Module(body=[
    node for node in ast.parse(SOURCE.read_text(encoding="utf-8")).body
    if isinstance(node, ast.FunctionDef) and node.name in {
        "process_touch_frame", "finish_gesture", "center_action", "rotation_action",
        "gesture_feedback", "gesture_modifiers", "dial_claims", "claimed_geometry",
        "active_function", "group_feedback", "highlight_group_entry", "choose_group_entry",
    }], type_ignores=[]), str(SOURCE), "exec")

CX, CY, RADIUS = 586, 573, 459.5


def circle(cx, cy, radius, count=72, start=0, sweep=360):
    return [(cx + radius * math.sin(math.radians(start + sweep * i / count)),
             cy - radius * math.cos(math.radians(start + sweep * i / count))) for i in range(count)]


class RotationTrackerTests(unittest.TestCase):
    def test_jitter_below_hysteresis_does_not_accumulate_but_slow_turns_do(self):
        tracker = RotationTracker(hysteresis=3, debounce_ms=0)
        tracker.update(10, 0, 90)
        for step in range(50):
            self.assertIsNone(tracker.update(10 + (1 if step % 2 else -1), step * .01, 90))
        self.assertEqual(tracker.accumulator, 0)
        for degrees in range(12, 60, 2):  # 2 degree steps still accumulate from the reference
            tracker.update(degrees, 1, 90)
        self.assertGreater(tracker.accumulator, 40)

    def test_crossing_reports_direction_speed_and_restarts(self):
        tracker = RotationTracker(hysteresis=1, debounce_ms=0)
        tracker.update(0, 0.0, 90)
        self.assertIsNone(tracker.update(45, 0.25, 90))
        self.assertEqual(tracker.progress(90), 50)
        direction, speed = tracker.update(95, 0.5, 90)
        self.assertEqual(direction, "clockwise")
        self.assertAlmostEqual(speed, 190.0)
        self.assertEqual(tracker.accumulator, 0)
        tracker.update(30, 0.6, 90)
        self.assertEqual(tracker.direction, "counterclockwise")
        self.assertEqual(tracker.progress(90), -72)

    def test_debounce_defers_a_crossing_and_reset_forgets_the_reference(self):
        tracker = RotationTracker(hysteresis=1, debounce_ms=30)
        tracker.update(0, 1.000, 10)
        self.assertIsNotNone(tracker.update(20, 1.010, 10))
        self.assertIsNone(tracker.update(40, 1.020, 10))
        self.assertIsNotNone(tracker.update(41, 1.050, 10))
        tracker.reset()
        self.assertFalse(tracker.active)
        self.assertIsNone(tracker.update(180, 2, 10), "first frame after reset only sets the reference")

    def test_acceleration_grows_only_for_fast_spins(self):
        self.assertEqual([scroll_acceleration_multiplier(speed) for speed in (10, 60, 150, 300, 1000)],
                         [1, 2, 3, 4, 6])

    def test_angles_and_slices_are_clockwise_from_the_top(self):
        self.assertAlmostEqual(touch_angle(0, -1), 0)
        self.assertAlmostEqual(touch_angle(1, 0), 90)
        self.assertAlmostEqual(touch_angle(-1, 0), 270)
        self.assertEqual([slice_index(angle, 4) for angle in (0, 89, 90, 359.999)], [0, 0, 1, 3])
        self.assertEqual(slice_index(10, 0), 0)


class SelectDialTouchTests(unittest.TestCase):
    def claims(self, x, y):
        return math.hypot(x - CX, y - CY) <= RADIUS

    def test_followed_touch_is_kept_and_palms_and_outsiders_are_ignored(self):
        touches = {
            3: (CX, CY - 300, None, (CX, CY - 300)),
            4: (CX + 100, CY, MT_TOOL_PALM, (CX + 100, CY)),
            5: (CX, CY, None, (4000, 2900)),  # began outside, slid onto the ring
        }
        self.assertEqual(select_dial_touch(touches, None, self.claims), (3, CX, CY - 300))
        moved = {3: (4000, 2900, None, (CX, CY - 300))}
        self.assertEqual(select_dial_touch(moved, 3, self.claims), (3, 4000, 2900))
        self.assertIsNone(select_dial_touch({4: touches[4], 5: touches[5]}, None, self.claims))

    def test_newest_claimed_touch_wins_without_a_followed_one(self):
        touches = {7: (CX, CY, None, (CX, CY)), 9: (CX + 10, CY, None, (CX + 10, CY))}
        self.assertEqual(select_dial_touch(touches, None, self.claims)[0], 9)
        self.assertEqual(select_dial_touch(touches, 42, self.claims)[0], 9)


class CalibrationTests(unittest.TestCase):
    def test_fit_circle_and_coverage(self):
        cx, cy, radius, rms = fit_circle(circle(600, 500, 400))
        self.assertAlmostEqual(cx, 600, places=6)
        self.assertAlmostEqual(cy, 500, places=6)
        self.assertAlmostEqual(radius, 400, places=6)
        self.assertLess(rms, 1e-6)
        self.assertIsNone(fit_circle([(0, 0), (1, 1), (2, 2)]))
        self.assertAlmostEqual(angular_coverage(circle(0, 0, 10, 36, sweep=180), 0, 0), 175, places=6)

    def test_guided_session_measures_ring_then_centre(self):
        session = CalibrationSession(now=0)
        for x, y in circle(CX, CY, RADIUS, sweep=120):
            session.add_point(x, y)
        session.finish_stroke()
        self.assertEqual((session.step, session.error), ("ring", "partial"))
        for x, y in circle(CX, CY, RADIUS):
            session.add_point(x, y)
        session.finish_stroke()
        self.assertEqual((session.step, session.error, session.state()["message"]), ("center", "", "trace_center"))
        for x, y in circle(CX + 300, CY, 182):
            session.add_point(x, y)
        session.finish_stroke()
        self.assertEqual(session.error, "not_center")
        for x, y in circle(CX + 2, CY - 1, 182):
            session.add_point(x, y)
        session.finish_stroke()
        self.assertTrue(session.done)
        self.assertEqual(session.result(), {"circle_center_x": CX, "circle_center_y": CY,
                                            "circle_diameter": 919, "center_button_diameter": 364})
        self.assertEqual(session.state()["message"], "finished")

    def test_ring_needs_the_whole_circle_and_covers_the_finger_wander(self):
        session = CalibrationSession(now=0)
        # Five sixths of the ring: on hardware such a trace put the centre 1.3 mm off.
        for x, y in circle(CX, CY, RADIUS, sweep=300):
            session.add_point(x, y)
        session.finish_stroke()
        self.assertEqual((session.step, session.error), ("ring", "partial"))
        # A finger following the edge wanders 15 units either side of it.
        for index, (x, y) in enumerate(circle(CX, CY, 400)):
            wander = 15 if index % 2 else -15
            angle = math.atan2(y - CY, x - CX)
            session.add_point(x + wander * math.cos(angle), y + wander * math.sin(angle))
        session.finish_stroke()
        self.assertEqual((session.step, session.error), ("center", ""))
        cx, cy, radius = session.circles["ring"]
        self.assertAlmostEqual(cx, CX, delta=1)
        self.assertAlmostEqual(cy, CY, delta=1)
        self.assertGreaterEqual(radius, 415, "touches on the outer side of the traced path stay on the dial")
        self.assertLess(radius, 440)

    def test_a_shaky_ring_trace_widens_the_dial_by_at_most_the_margin(self):
        session = CalibrationSession(now=0)
        # 25 units either side of the traced edge, as a hurried hand draws it.
        for index, (x, y) in enumerate(circle(CX, CY, 400)):
            wander = 25 if index % 2 else -25
            angle = math.atan2(y - CY, x - CX)
            session.add_point(x + wander * math.cos(angle), y + wander * math.sin(angle))
        session.finish_stroke()
        self.assertEqual((session.step, session.error), ("center", ""))
        self.assertGreater(2 * session.measured["rms"], CalibrationSession.MAX_RING_MARGIN)
        self.assertAlmostEqual(session.circles["ring"][2], 400 + CalibrationSession.MAX_RING_MARGIN, delta=2)

    def test_short_or_wobbly_strokes_are_rejected(self):
        session = CalibrationSession(now=0)
        for x, y in circle(CX, CY, RADIUS, count=10):
            session.add_point(x, y)
        session.finish_stroke()
        self.assertEqual(session.error, "too_short")
        for index, (x, y) in enumerate(circle(CX, CY, RADIUS)):
            wobble = 120 if index % 2 else -120
            session.add_point(x + wobble, y)
        session.finish_stroke()
        self.assertEqual(session.error, "not_round")
        self.assertTrue(session.expired(CalibrationSession.TIMEOUT_SECONDS + 1))

    def test_centre_button_trace_with_finger_wobble_is_accepted(self):
        # About 0.8 mm of radial wobble on a 364-unit button, as a real finger
        # traces it: 14 % of the button's radius but 5 % of the dial's.
        session = CalibrationSession(now=0)
        for x, y in circle(CX, CY, RADIUS):
            session.add_point(x, y)
        session.finish_stroke()
        for index, (x, y) in enumerate(circle(CX, CY, 182)):
            wobble = 25 if index % 2 else -25
            angle = math.atan2(y - CY, x - CX)
            session.add_point(x + wobble * math.cos(angle), y + wobble * math.sin(angle))
        session.finish_stroke()
        self.assertEqual(session.error, "")
        self.assertTrue(session.done)
        self.assertAlmostEqual(session.result()["center_button_diameter"], 364, delta=6)
        self.assertEqual(session.measured["points"], 72)


class ContactOriginTests(unittest.TestCase):
    def feed(self, contacts, *events):
        for name, value in events:
            contacts.feed(name, value)
        contacts.feed("SYN_REPORT", 0)

    def test_origins_follow_touch_down_and_tools_are_reported(self):
        contacts = ContactState()
        contacts.synchronized = True
        self.feed(contacts, ("ABS_MT_SLOT", 0), ("ABS_MT_TRACKING_ID", 5),
                  ("ABS_MT_POSITION_X", 100), ("ABS_MT_POSITION_Y", 200), ("BTN_TOUCH", 1))
        self.feed(contacts, ("ABS_MT_POSITION_X", 150))
        self.feed(contacts, ("ABS_MT_SLOT", 1), ("ABS_MT_TRACKING_ID", 6), ("ABS_MT_TOOL_TYPE", MT_TOOL_PALM),
                  ("ABS_MT_POSITION_X", 900), ("ABS_MT_POSITION_Y", 800))
        self.assertEqual(contacts.touches(), {5: (150, 200, None, (100, 200)),
                                              6: (900, 800, MT_TOOL_PALM, (900, 800))})
        self.feed(contacts, ("ABS_MT_SLOT", 0), ("ABS_MT_TRACKING_ID", -1))
        self.assertEqual(set(contacts.touches()), {6})
        self.assertEqual(set(contacts.origins), {6})


class DriverFrameTests(unittest.TestCase):
    """process_touch_frame with a real ContactState and a direct relative scroll."""

    def setUp(self):
        self.contacts = ContactState()
        self.contacts.synchronized = True
        self.sent = []

        def emulate(mapping, action, pressed, modifiers, duration=0, scale=1):
            shortcut = matching_action(mapping, action, pressed, modifiers, duration)
            if shortcut is not None:
                self.sent.append((action, scale))
            return shortcut

        snapshot = SimpleNamespace(
            prepared=SimpleNamespace(settings={}, modifiers=frozenset()),
            profile={"clockwise": [{"key": ["REL_WHEEL"], "event_values": [1], "trigger": "immediate"}],
                     "counterclockwise": [{"key": ["REL_WHEEL"], "event_values": [-1], "trigger": "immediate"}]},
            function_names=(), function_titles=(), function_icons=(),
            geometry=Geometry(CX, CY, RADIUS, 182, (4395, 4645, 0, 250)),
        )
        self.namespace = {
            "runtime": SimpleNamespace(contacts=self.contacts, gesture=GestureState(), current=snapshot,
                                       invalidate_metadata=mock.Mock(), request_metadata=mock.Mock()),
            "dialpad": True, "socket_enabled": False, "pressed_keys": frozenset(),
            "activation_time": 1, "default_treshold": 30,
            "socket_send_progress_above_treshold": 120, "multi_app_mode_icons": [],
            "emulate_shortcuts": emulate, "matching_action": matching_action,
            "select_dial_touch": select_dial_touch, "slice_index": slice_index,
            "scroll_acceleration_multiplier": scroll_acceleration_multiplier,
            "set_touchpad_prop_send_events": mock.Mock(), "request_action_metadata": mock.Mock(),
            "passthrough": None,
            "request_ring_metadata": mock.Mock(), "send_to_socket": mock.Mock(),
            "toggle_top_right_icon": mock.Mock(), "execute_command": mock.Mock(),
            "are_modifier_keys_pressed": mock.Mock(return_value=True),
        }
        exec(DRIVER, self.namespace)

    def frame(self, now, *events):
        for name, value in events:
            self.contacts.feed(name, value)
        self.contacts.feed("SYN_REPORT", 0)
        self.namespace["process_touch_frame"](now)

    def ring(self, angle):
        return (round(CX + 300 * math.sin(math.radians(angle))), round(CY - 300 * math.cos(math.radians(angle))))

    def put(self, slot, tracking_id=None, point=None, tool=None):
        events = [("ABS_MT_SLOT", slot)]
        if tracking_id is not None:
            events.append(("ABS_MT_TRACKING_ID", tracking_id))
        if tool is not None:
            events.append(("ABS_MT_TOOL_TYPE", tool))
        if point is not None:
            events += [("ABS_MT_POSITION_X", point[0]), ("ABS_MT_POSITION_Y", point[1])]
        return events

    def test_slow_turn_scrolls_one_step_and_fast_spin_accelerates(self):
        self.frame(0.0, *self.put(0, 1, self.ring(0)), ("BTN_TOUCH", 1))
        self.frame(1.0, *self.put(0, point=self.ring(40)))
        self.assertEqual(self.sent, [("clockwise", 1)])
        self.frame(1.1, *self.put(0, point=self.ring(80)))
        self.assertEqual(self.sent[-1][1], scroll_acceleration_multiplier(400))

    def test_palm_and_second_hand_do_not_steal_or_feed_the_dial(self):
        self.frame(0.0, *self.put(0, 1, self.ring(0)), ("BTN_TOUCH", 1))
        # A palm on the ring and a pointer finger elsewhere move a lot.
        self.frame(0.1, *self.put(1, 2, self.ring(180), MT_TOOL_PALM), *self.put(2, 3, (4000, 2800)))
        for angle in range(190, 360, 20):
            self.frame(0.2 + angle / 1000, *self.put(1, point=self.ring(angle)), *self.put(2, point=(4000 - angle, 2800)))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.namespace["runtime"].gesture.touch_id, 1)
        # Lifting the followed finger releases the dial although others stay down.
        self.frame(1.0, *self.put(0, -1))
        self.assertFalse(self.namespace["runtime"].gesture.active)

    def test_contact_that_began_outside_the_ring_never_turns_the_dial(self):
        self.frame(0.0, *self.put(0, 1, (4000, 2800)), ("BTN_TOUCH", 1))
        for angle in range(0, 360, 30):
            self.frame(0.1 + angle / 1000, *self.put(0, point=self.ring(angle)))
        self.assertFalse(self.namespace["runtime"].gesture.active)
        self.assertEqual(self.sent, [])
        self.namespace["set_touchpad_prop_send_events"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
