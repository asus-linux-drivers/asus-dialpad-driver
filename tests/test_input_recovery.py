"""SYN_DROPPED recovery through the actual driver functions, without input nodes.

The driver module opens hardware at import time, so the input-loop functions are
compiled from its AST into a namespace of fakes (the same approach as
test_overlay.py). The fakes model the libevdev cache that sync() refreshes.
"""
import ast
import os
from pathlib import Path
import selectors
from types import SimpleNamespace
import unittest
from unittest import mock

from libevdev import EV_ABS, EV_KEY, EV_SYN, InputEvent, device

from dialpad_gesture import scroll_acceleration_multiplier, select_dial_touch, slice_index
from dialpad_passthrough import TouchpadPassthrough
from dialpad_runtime import CONTACT_KEYS, ContactState, Geometry, GestureState, matching_action

SOURCE = Path(__file__).resolve().parents[1] / "dialpad.py"
FUNCTIONS = {
    "synchronize_touchpad", "listen_touchpad_events", "process_touch_frame", "finish_gesture",
    "dial_claims", "claimed_geometry", "owns_contact", "update_touchpad_owner", "stop_passthrough",
    "center_action", "rotation_action", "gesture_feedback", "gesture_modifiers",
    "active_function", "group_feedback", "highlight_group_entry", "choose_group_entry",
    "touch_frame", "calibrating", "deactivate_after_inactivity",
    "listen_keyboard_events",
}
TREE = ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE))
CODE = compile(ast.Module(body=[node for node in TREE.body
                                if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS],
                          type_ignores=[]), str(SOURCE), "exec")

CENTER_X, CENTER_Y = 586, 573
RING_TOP = (CENTER_X, CENTER_Y - 300)


class Readable:
    """An always-readable selectable object (a pipe at end of file)."""

    def __init__(self):
        self.reader, writer = os.pipe()
        os.close(writer)

    def fileno(self):
        return self.reader

    def drain(self):
        pass

    def close(self):
        os.close(self.reader)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeTouchpad:
    """One type-B slot; ``script`` steps are event frames or a drop with resync state."""

    def __init__(self, namespace, script):
        self.namespace = namespace
        self.script = list(script)
        self.sync_count = 0
        self.pending_sync = []
        self.value = {EV_KEY.BTN_TOUCH: 0, EV_KEY.BTN_TOOL_FINGER: 0, EV_KEY.BTN_LEFT: 0,
                      EV_ABS.ABS_X: 0, EV_ABS.ABS_Y: 0}
        self.slots = [{EV_ABS.ABS_MT_TRACKING_ID: -1, EV_ABS.ABS_MT_POSITION_X: 0,
                       EV_ABS.ABS_MT_POSITION_Y: 0}]
        self.num_slots = 1
        self.current_slot = 0
        # An empty pipe: no input is waiting when the driver grabs.
        self.fd, self._writer = os.pipe()
        self.grabs = []

    def grab(self):
        self.grabs.append("grab")

    def ungrab(self):
        self.grabs.append("ungrab")

    def has(self, code):
        return code in self.value

    def apply(self, code, value):
        if code in (EV_ABS.ABS_MT_TRACKING_ID, EV_ABS.ABS_MT_POSITION_X, EV_ABS.ABS_MT_POSITION_Y):
            self.slots[self.current_slot][code] = value
        elif code == EV_ABS.ABS_MT_SLOT:
            self.current_slot = value
        elif code in self.value:
            self.value[code] = value

    def events(self):
        if not self.script:
            self.namespace["stop_threads"] = True
            return
        kind, payload = self.script.pop(0)
        if kind == "call":
            payload()
            return
        if kind == "drop":
            self.pending_sync = payload
            yield InputEvent(EV_SYN.SYN_DROPPED, 0)
            raise device.EventsDroppedException()
        for code, value in payload:
            self.apply(code, value)
            yield InputEvent(code, value)

    def sync(self):
        self.sync_count += 1
        for code, value in self.pending_sync:
            self.apply(code, value)
            yield InputEvent(code, value)
        self.pending_sync = []


def touch(x, y, tracking_id=1):
    return [(EV_ABS.ABS_MT_SLOT, 0), (EV_ABS.ABS_MT_TRACKING_ID, tracking_id),
            (EV_ABS.ABS_MT_POSITION_X, x), (EV_ABS.ABS_MT_POSITION_Y, y),
            (EV_KEY.BTN_TOUCH, 1), (EV_KEY.BTN_TOOL_FINGER, 1), (EV_SYN.SYN_REPORT, 0)]


def move(x, y):
    return [(EV_ABS.ABS_MT_POSITION_X, x), (EV_ABS.ABS_MT_POSITION_Y, y), (EV_SYN.SYN_REPORT, 0)]


def lift():
    return [(EV_ABS.ABS_MT_TRACKING_ID, -1), (EV_KEY.BTN_TOUCH, 0), (EV_KEY.BTN_TOOL_FINGER, 0),
            (EV_SYN.SYN_REPORT, 0)]


class FakeClone:
    evbits = {EV_ABS: [EV_ABS.ABS_X, EV_ABS.ABS_Y, EV_ABS.ABS_MT_SLOT, EV_ABS.ABS_MT_TRACKING_ID,
                       EV_ABS.ABS_MT_POSITION_X, EV_ABS.ABS_MT_POSITION_Y],
              EV_KEY: [EV_KEY.BTN_TOUCH, EV_KEY.BTN_TOOL_FINGER, EV_KEY.BTN_LEFT]}
    _uinput = None

    def __init__(self):
        self.frames = []

    def send_events(self, events):
        self.frames.append([(event.code.name, event.value) for event in events])


class InputRecoveryTests(unittest.TestCase):
    def namespace(self, script):
        profile = {
            "center": [{"trigger": "release", "command": "must-not-run"}],
            "Volume": {"title": "Volume", "command": "must-not-run"},
        }
        snapshot = SimpleNamespace(
            prepared=SimpleNamespace(settings={}, modifiers=frozenset()),
            profile=profile, function_names=("Volume", None, None), function_titles=("Volume", None, None),
            function_icons=(None,) * 3,
            geometry=Geometry(CENTER_X, CENTER_Y, 459.5, 182, (4395, 4645, 0, 250)),
        )
        clock = iter(range(1, 1_000_000))
        self.executed = []

        def emulate_shortcuts(*args):
            shortcut = matching_action(*args[:5])
            if shortcut is not None:
                self.executed.append(shortcut)
            return shortcut

        wakeup = Readable()
        input_fd = Readable()
        self.addCleanup(wakeup.close)
        self.addCleanup(input_fd.close)
        namespace = {
            "stop_threads": False, "selectors": selectors, "device": device,
            "EV_SYN": EV_SYN, "EV_KEY": EV_KEY, "EV_ABS": EV_ABS, "CONTACT_KEYS": CONTACT_KEYS,
            "time": lambda: next(clock), "log": mock.Mock(), "fd_t": input_fd,
            "runtime": SimpleNamespace(
                contacts=ContactState(), gesture=GestureState(), current=snapshot, wakeup=wakeup,
                messages=lambda: [], commit=mock.Mock(), metadata_result=lambda: None,
                invalidate_metadata=mock.Mock(), request_metadata=mock.Mock()),
            "last_event_time": None, "pressed_keys": frozenset(), "multi_app_mode_icons": [None] * 3,
            "dialpad": True, "socket_enabled": False, "activation_time": 1,
            "disable_due_inactivity_time": 0, "default_treshold": 90,
            "socket_send_progress_above_treshold": 120,
            "emulate_shortcuts": emulate_shortcuts, "matching_action": matching_action,
            "select_dial_touch": select_dial_touch, "slice_index": slice_index,
            "scroll_acceleration_multiplier": scroll_acceleration_multiplier,
            "execute_command": mock.Mock(), "set_touchpad_prop_send_events": mock.Mock(),
            "request_action_metadata": mock.Mock(), "request_ring_metadata": mock.Mock(),
            "send_to_socket": mock.Mock(), "toggle_top_right_icon": mock.Mock(),
            "are_modifier_keys_pressed": mock.Mock(return_value=True),
            "deactivate_dialpad": mock.Mock(), "passthrough": None, "calibration": None,
        }
        exec(CODE, namespace)
        namespace["d_t"] = touchpad = FakeTouchpad(namespace, script)
        self.addCleanup(os.close, touchpad.fd)
        self.addCleanup(os.close, touchpad._writer)
        return namespace

    def test_many_overruns_resynchronize_without_recursion_or_actions(self):
        namespace = self.namespace([("drop", [])] * 1500)
        namespace["listen_touchpad_events"]()
        # One startup synchronization plus one per overrun, all in the same loop.
        self.assertEqual(namespace["d_t"].sync_count, 1501)
        self.assertEqual(self.executed, [])
        namespace["log"].exception.assert_not_called()

    def test_sync_events_update_contact_state_but_are_not_replayed_as_gestures(self):
        namespace = self.namespace([("drop", touch(CENTER_X, CENTER_Y)[:-1]), ("events", lift())])
        namespace["listen_touchpad_events"]()
        self.assertEqual(self.executed, [])
        namespace["execute_command"].assert_not_called()
        self.assertFalse(namespace["runtime"].contacts.touching)

    def test_interrupted_center_gesture_restores_pointer_and_waits_for_release(self):
        namespace = self.namespace([
            ("events", touch(*RING_TOP)),
            ("events", move(CENTER_X, CENTER_Y)),
            # The finger is still in the centre when frames are lost.
            ("drop", []),
            ("events", move(CENTER_X + 5, CENTER_Y)),
            ("events", lift()),
            # A later gesture works normally.
            ("events", touch(*RING_TOP, tracking_id=2)),
            ("events", lift()),
        ])
        namespace["listen_touchpad_events"]()
        self.assertEqual(self.executed, [], "the interrupted centre release must not run")
        namespace["execute_command"].assert_not_called()
        self.assertEqual([call.args for call in namespace["set_touchpad_prop_send_events"].call_args_list],
                         [(0,), (1,), (0,), (1,)])
        self.assertEqual(namespace["d_t"].sync_count, 2)
        namespace["log"].exception.assert_not_called()

    def test_dial_touches_never_reach_the_pointer_while_other_touches_do(self):
        outside = (100, 900)
        namespace = self.namespace([
            ("events", []),
            ("events", touch(*RING_TOP)),
            ("events", move(RING_TOP[0] + 40, RING_TOP[1] + 10)),
            ("events", lift()),
            ("events", touch(*outside, tracking_id=2)),
            ("events", move(outside[0] + 30, outside[1])),
            ("events", lift()),
        ])
        touchpad = namespace["d_t"]
        touchpad.script.append(("call", lambda: namespace.update(dialpad=False)))
        clone = FakeClone()
        namespace["passthrough"] = TouchpadPassthrough(touchpad, clone)
        namespace["listen_touchpad_events"]()

        self.assertEqual(touchpad.grabs, ["grab", "ungrab"],
                         "grabbed while the DialPad is on, released once it is off")
        forwarded = [event for frame in clone.frames for event in frame]
        self.assertNotIn(("ABS_MT_TRACKING_ID", 1), forwarded)
        self.assertNotIn(("ABS_MT_POSITION_Y", RING_TOP[1]), forwarded)
        self.assertEqual(clone.frames[0][:4], [
            ("ABS_MT_SLOT", 0), ("ABS_MT_TRACKING_ID", 2),
            ("ABS_MT_POSITION_X", outside[0]), ("ABS_MT_POSITION_Y", outside[1])])
        self.assertIn(("ABS_MT_POSITION_X", outside[0] + 30), clone.frames[1])
        self.assertEqual(clone.frames[-1], [("ABS_MT_TRACKING_ID", -1), ("BTN_TOUCH", 0),
                                            ("BTN_TOOL_FINGER", 0), ("SYN_REPORT", 0)])
        # The grab, not the desktop's send-events switch, hides the dial touch.
        namespace["set_touchpad_prop_send_events"].assert_not_called()
        namespace["log"].warning.assert_not_called()

    def test_keyboard_resumes_with_actual_modifier_state(self):
        namespace = self.namespace([])
        submitted = []
        namespace["runtime"].submit = lambda kind, value: submitted.append((kind, value))
        keyboard_fd = Readable()
        self.addCleanup(keyboard_fd.close)

        class FakeKeyboard:
            evbits = {EV_KEY: [EV_KEY.KEY_LEFTSHIFT, EV_KEY.KEY_LEFTALT, EV_KEY.KEY_A]}

            def __init__(self):
                self.value = {EV_KEY.KEY_LEFTSHIFT: 0, EV_KEY.KEY_LEFTALT: 0, EV_KEY.KEY_A: 0}
                self.round = 0

            def events(self):
                self.round += 1
                if self.round == 1:
                    self.value[EV_KEY.KEY_LEFTSHIFT] = 1
                    yield InputEvent(EV_KEY.KEY_LEFTSHIFT, 1)
                elif self.round == 2:
                    yield InputEvent(EV_SYN.SYN_DROPPED, 0)
                    raise device.EventsDroppedException()
                else:
                    namespace["stop_threads"] = True

            def sync(self):
                self.value.update({EV_KEY.KEY_LEFTSHIFT: 0, EV_KEY.KEY_LEFTALT: 1})
                yield InputEvent(EV_KEY.KEY_LEFTSHIFT, 0)

        namespace.update(keyboard="9", os=os, open=lambda *args, **kwargs: keyboard_fd,
                         Device=lambda _: FakeKeyboard())
        namespace["listen_keyboard_events"]()
        namespace["log"].exception.assert_not_called()
        self.assertEqual(submitted[-1], ("pressed_keys", frozenset({EV_KEY.KEY_LEFTALT})))
        self.assertIn(("pressed_keys", frozenset({EV_KEY.KEY_LEFTSHIFT})), submitted)


if __name__ == "__main__":
    unittest.main()
