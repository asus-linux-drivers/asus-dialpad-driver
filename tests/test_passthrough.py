import os
import unittest

from libevdev import EV_ABS, EV_KEY

from dialpad_passthrough import ContactForwarder, TouchpadPassthrough

CAPABILITIES = {
    "ABS_MT_SLOT", "ABS_MT_TRACKING_ID", "ABS_MT_POSITION_X", "ABS_MT_POSITION_Y",
    "ABS_X", "ABS_Y", "BTN_TOUCH", "BTN_TOOL_FINGER", "BTN_TOOL_DOUBLETAP", "BTN_LEFT",
}


def dial(x, y):
    """The left half of the touchpad is the dial in these tests."""
    return x < 1000


def down(slot, tracking_id, x, y):
    return [("ABS_MT_SLOT", slot), ("ABS_MT_TRACKING_ID", tracking_id),
            ("ABS_MT_POSITION_X", x), ("ABS_MT_POSITION_Y", y)]


def up(slot):
    return [("ABS_MT_SLOT", slot), ("ABS_MT_TRACKING_ID", -1)]


def moved(slot, x, y):
    return [("ABS_MT_SLOT", slot), ("ABS_MT_POSITION_X", x), ("ABS_MT_POSITION_Y", y)]


class ContactForwarderTests(unittest.TestCase):
    def setUp(self):
        self.forwarder = ContactForwarder(CAPABILITIES)

    def frame(self, *events):
        for name, value in events:
            self.forwarder.feed(name, value)
        return self.forwarder.frame(dial)

    def test_dial_contacts_are_hidden_and_the_rest_keep_their_own_finger_count(self):
        self.assertEqual(self.frame(*down(0, 10, 500, 300), ("BTN_TOUCH", 1),
                                    ("BTN_TOOL_FINGER", 1)), [])
        self.assertEqual(self.frame(*down(1, 11, 2000, 300), ("BTN_TOOL_FINGER", 0),
                                    ("BTN_TOOL_DOUBLETAP", 1)), [
            ("ABS_MT_SLOT", 1), ("ABS_MT_TRACKING_ID", 11), ("ABS_MT_POSITION_X", 2000),
            ("ABS_MT_POSITION_Y", 300), ("BTN_TOUCH", 1), ("BTN_TOOL_FINGER", 1),
            ("ABS_X", 2000), ("ABS_Y", 300), ("SYN_REPORT", 0)])
        self.assertEqual(self.frame(*moved(0, 520, 310)), [], "the dial finger never moves the pointer")
        self.assertEqual(self.frame(*up(1), ("BTN_TOOL_DOUBLETAP", 0), ("BTN_TOOL_FINGER", 1)), [
            ("ABS_MT_TRACKING_ID", -1), ("BTN_TOUCH", 0), ("BTN_TOOL_FINGER", 0),
            ("SYN_REPORT", 0)])
        self.assertEqual(self.frame(*up(0), ("BTN_TOUCH", 0), ("BTN_TOOL_FINGER", 0)), [])

    def test_ownership_is_decided_where_a_contact_touches_down(self):
        self.frame(*down(0, 1, 2000, 300))
        entering = self.frame(*moved(0, 500, 300))
        self.assertIn(("ABS_MT_POSITION_X", 500), entering,
                      "a pointer touch that slides onto the dial still moves the pointer")
        self.frame(*up(0))
        self.frame(*down(0, 2, 500, 300))
        self.assertEqual(self.frame(*moved(0, 2000, 300)), [],
                         "a dial touch that slides off the dial never moves the pointer")

    def test_a_button_pressed_with_only_dial_fingers_is_held_back_until_released(self):
        self.frame(*down(0, 1, 500, 300))
        self.assertEqual(self.frame(("BTN_LEFT", 1)), [])
        events = self.frame(*down(1, 2, 2000, 300))
        self.assertNotIn(("BTN_LEFT", 1), events, "the press is not delivered halfway")
        self.assertNotIn(("BTN_LEFT", 0), self.frame(("BTN_LEFT", 0)))
        self.assertIn(("BTN_LEFT", 1), self.frame(("BTN_LEFT", 1)))
        self.assertIn(("BTN_LEFT", 0), self.frame(("BTN_LEFT", 0)))

    def test_a_forwarded_touch_carries_slot_values_the_kernel_did_not_repeat(self):
        self.frame(*down(0, 1, 2000, 300))
        self.frame(*up(0))
        self.frame(*down(0, 2, 500, 300))
        self.frame(*moved(0, 2100, 700))
        self.frame(*up(0))
        # The device repeats neither coordinate: the hidden touch ended there.
        self.assertEqual(self.frame(("ABS_MT_SLOT", 0), ("ABS_MT_TRACKING_ID", 3)), [
            ("ABS_MT_TRACKING_ID", 3), ("ABS_MT_POSITION_X", 2100), ("ABS_MT_POSITION_Y", 700),
            ("BTN_TOUCH", 1), ("BTN_TOOL_FINGER", 1), ("ABS_X", 2100), ("ABS_Y", 700),
            ("SYN_REPORT", 0)])

    def test_resynchronization_lifts_a_forwarded_touch_lost_with_the_events(self):
        self.frame(*down(0, 1, 2000, 300))
        self.forwarder.resynchronize({0: {"ABS_MT_TRACKING_ID": -1, "ABS_MT_POSITION_X": 2000,
                                          "ABS_MT_POSITION_Y": 300}}, 0, {"BTN_LEFT": 0})
        self.assertEqual(self.forwarder.frame(dial), [
            ("ABS_MT_TRACKING_ID", -1), ("BTN_TOUCH", 0), ("BTN_TOOL_FINGER", 0), ("SYN_REPORT", 0)])

    def test_release_lifts_everything_the_clone_holds(self):
        self.frame(*down(2, 1, 2000, 300), ("BTN_LEFT", 1))
        self.assertEqual(self.forwarder.release(), [
            ("ABS_MT_TRACKING_ID", -1), ("BTN_TOUCH", 0), ("BTN_TOOL_FINGER", 0),
            ("BTN_LEFT", 0), ("SYN_REPORT", 0)])
        self.assertEqual(self.forwarder.release(), [])


class FakeClone:
    evbits = {EV_ABS: [EV_ABS.ABS_X, EV_ABS.ABS_Y, EV_ABS.ABS_MT_SLOT, EV_ABS.ABS_MT_TRACKING_ID,
                       EV_ABS.ABS_MT_POSITION_X, EV_ABS.ABS_MT_POSITION_Y],
              EV_KEY: [EV_KEY.BTN_TOUCH, EV_KEY.BTN_TOOL_FINGER, EV_KEY.BTN_LEFT]}
    _uinput = None

    def __init__(self):
        self.frames = []

    def send_events(self, events):
        self.frames.append([(event.code.name, event.value) for event in events])


class FakeSource:
    def __init__(self):
        self.reader, self.writer = os.pipe()
        self.calls = []

    @property
    def fd(self):
        return self.reader

    def grab(self):
        self.calls.append("grab")

    def ungrab(self):
        self.calls.append("ungrab")


class TouchpadPassthroughTests(unittest.TestCase):
    def setUp(self):
        self.source, self.clone = FakeSource(), FakeClone()
        self.addCleanup(os.close, self.source.reader)
        self.addCleanup(os.close, self.source.writer)
        self.passthrough = TouchpadPassthrough(self.source, self.clone)

    def test_pending_input_postpones_the_grab_so_libinput_sees_the_touch_end(self):
        os.write(self.source.writer, b"x")
        self.assertFalse(self.passthrough.set_grabbed(True))
        self.assertEqual(self.source.calls, [])
        os.read(self.source.reader, 1)
        self.assertTrue(self.passthrough.set_grabbed(True))
        self.assertEqual(self.source.calls, ["grab"])

    def test_close_lifts_the_clone_before_returning_the_touchpad(self):
        self.passthrough.set_grabbed(True)
        for name, value in down(0, 1, 2000, 300):
            self.passthrough.feed(name, value)
        self.passthrough.flush(dial)
        self.passthrough.close()
        self.assertEqual(self.source.calls, ["grab", "ungrab"])
        self.assertEqual(self.clone.frames[-1], [
            ("ABS_MT_TRACKING_ID", -1), ("BTN_TOUCH", 0), ("BTN_TOOL_FINGER", 0), ("SYN_REPORT", 0)])
        self.assertFalse(self.passthrough.grabbed)


if __name__ == "__main__":
    unittest.main()
