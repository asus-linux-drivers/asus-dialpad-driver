"""Schema 2: groups, macros, modifier alternatives and window-title contexts."""
import ast
import copy
import math
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import dialpad_layout as model
from dialpad_gesture import scroll_acceleration_multiplier, select_dial_touch, slice_index
from dialpad_layout_linux import compile_contexts, compile_layout
from dialpad_runtime import (
    ActionWorker, ContactState, Geometry, GestureState, action_capabilities, matching_action,
    select_profile,
)

GEOMETRY = {"top_right_icon_width": 250, "top_right_icon_height": 250, "circle_diameter": 919,
            "center_button_diameter": 364, "circle_center_x": 586, "circle_center_y": 573}
DOCUMENT = {
    "schema_version": 2,
    "geometry": GEOMETRY,
    "app_shortcuts": {
        "code": {
            "center": [{"trigger": "release"}],
            "Media": {"title": "Media", "icon": "folder", "items": {
                "Volume": {"title": "Volume",
                           "clockwise": [{"key": "KEY_VOLUMEUP", "trigger": "immediate"}],
                           "counterclockwise": [{"key": "KEY_VOLUMEDOWN", "trigger": "immediate"}]},
                "Notify": {"title": "Notify", "command": "notify-send hi"},
            }},
            "Zoom": {"clockwise": [
                {"key": "KEY_EQUAL", "modifier": ["KEY_LEFTCTRL", "KEY_RIGHTCTRL"], "trigger": "immediate"},
                {"steps": [{"key": ["KEY_LEFTCTRL", "KEY_S"]}, {"wait": 0.2},
                           {"command": "notify-send saved"}, {"key": "REL_WHEEL", "value": [1]}],
                 "trigger": "immediate"},
            ]},
        },
        "none": {},
    },
    "contexts": {"code": [{"name": "Python", "title": ".py | Python", "profile": {"Run": {"command": "make"}}}]},
}


class NamedCodes:
    """A libevdev event family whose codes are their names."""

    def __getattr__(self, name):
        return name


EVENTS = SimpleNamespace(EV_KEY=NamedCodes(), EV_REL=NamedCodes())


def compiled_fixture():
    layout = model.normalize_document(copy.deepcopy(DOCUMENT))
    return (compile_layout(layout, libevdev_module=EVENTS),
            compile_contexts(layout, libevdev_module=EVENTS))


def issue_paths(document):
    try:
        model.normalize_document(document)
    except model.ValidationError as error:
        return {issue.path for issue in error.issues}
    raise AssertionError("the document was accepted")


class ModelTests(unittest.TestCase):
    def test_groups_macros_alternatives_and_contexts_round_trip(self):
        layout = model.normalize_document(copy.deepcopy(DOCUMENT))
        code = layout.profiles["code"]
        media = code.functions["Media"]
        self.assertEqual(list(media.items), ["Volume", "Notify"])
        self.assertEqual(media.items["Notify"].command, "notify-send hi")
        zoom = code.functions["Zoom"].actions["clockwise"]
        self.assertEqual(zoom[0].modifiers, ("KEY_LEFTCTRL", "KEY_RIGHTCTRL"))
        self.assertEqual(zoom[1].kind, "macro")
        self.assertEqual([step.kind for step in zoom[1].steps], ["keys", "wait", "command", "relative"])
        self.assertEqual(zoom[1].steps[3].values, (1,))
        context = layout.contexts["code"][0]
        self.assertEqual((context.name, context.alternatives), ("Python", (".py", "python")))
        self.assertEqual(list(context.profile.functions), ["Run"])
        self.assertEqual(model.parse_json(model.dumps_layout(layout)).document, DOCUMENT)

    def test_schema_1_rejects_every_schema_2_feature_where_it_is_used(self):
        document = copy.deepcopy(DOCUMENT)
        document["schema_version"] = 1
        self.assertEqual(issue_paths(document), {
            "$.contexts", "$.app_shortcuts.code.Media.items",
            "$.app_shortcuts.code.Zoom.clockwise[0].modifier",
            "$.app_shortcuts.code.Zoom.clockwise[1].steps",
        })

    def test_invalid_schema_2_shapes_report_their_paths(self):
        code = "$.app_shortcuts.code"
        cases = (
            (lambda raw: raw["app_shortcuts"]["code"]["Media"]["items"]["Volume"].update(items={"A": {}}),
             code + ".Media.items.Volume.items"),
            (lambda raw: raw["app_shortcuts"]["code"]["Media"].update(command="x"), code + ".Media.items"),
            (lambda raw: raw["app_shortcuts"]["code"]["Media"].update(items={}), code + ".Media.items"),
            (lambda raw: raw["app_shortcuts"]["code"]["Zoom"]["clockwise"][1].update(steps=[]),
             code + ".Zoom.clockwise[1].steps"),
            (lambda raw: raw["app_shortcuts"]["code"]["Zoom"]["clockwise"][1].update(key="KEY_A"),
             code + ".Zoom.clockwise[1].steps"),
            (lambda raw: raw["app_shortcuts"]["code"]["Zoom"]["clockwise"][1]["steps"][1].update(key="KEY_A"),
             code + ".Zoom.clockwise[1].steps[1]"),
            (lambda raw: raw["app_shortcuts"]["code"]["Zoom"]["clockwise"][1]["steps"][1].update(wait=61),
             code + ".Zoom.clockwise[1].steps[1].wait"),
            (lambda raw: raw["app_shortcuts"]["code"]["Zoom"]["clockwise"][1]["steps"][1].update(wait=0),
             code + ".Zoom.clockwise[1].steps[1].wait"),
            (lambda raw: raw["app_shortcuts"]["code"]["Zoom"]["clockwise"][1]["steps"][0].update(value=[1, 1]),
             code + ".Zoom.clockwise[1].steps[0].value"),
            (lambda raw: raw["app_shortcuts"]["code"]["Zoom"]["clockwise"][0].update(modifier=[]),
             code + ".Zoom.clockwise[0].modifier"),
            (lambda raw: raw["contexts"]["code"][0].update(title=" | "), "$.contexts.code[0].title"),
            (lambda raw: raw["contexts"]["code"][0].update(title="x" * 201), "$.contexts.code[0].title"),
            (lambda raw: raw["contexts"]["code"][0].pop("profile"), "$.contexts.code[0].profile"),
            (lambda raw: raw["contexts"].update(missing=[{"title": "a", "profile": {}}]), "$.contexts.missing"),
            (lambda raw: raw["contexts"].update(code=[]), "$.contexts.code"),
        )
        for change, path in cases:
            with self.subTest(path=path):
                document = copy.deepcopy(DOCUMENT)
                change(document)
                self.assertIn(path, issue_paths(document))


class CompiledTests(unittest.TestCase):
    def setUp(self):
        self.compiled, self.contexts = compiled_fixture()

    def test_steps_items_and_alternatives_compile_to_runtime_entries(self):
        code = self.compiled["code"]
        self.assertEqual(code["Media"]["items"]["Volume"]["clockwise"][0]["key"], "KEY_VOLUMEUP")
        zoom = code["Zoom"]["clockwise"]
        self.assertEqual(zoom[0]["modifier"], ("KEY_LEFTCTRL", "KEY_RIGHTCTRL"))
        self.assertEqual(zoom[1]["steps"], [
            {"key": ["KEY_LEFTCTRL", "KEY_S"]}, {"wait": 0.2}, {"command": "notify-send saved"},
            {"key": ["REL_WHEEL"], "event_values": [1]}])
        self.assertEqual(self.contexts, {"code": (((".py", "python"), {"Run": {"command": "make"}}),)})
        keys, modifiers = action_capabilities(self.compiled, self.contexts)
        self.assertLessEqual({"KEY_VOLUMEUP", "KEY_VOLUMEDOWN", "KEY_S", "KEY_EQUAL", "REL_WHEEL"}, keys)
        self.assertEqual(modifiers, {"KEY_LEFTCTRL", "KEY_RIGHTCTRL"})

    def test_either_alternative_selects_the_modifier_variant(self):
        zoom = self.compiled["code"]["Zoom"]
        for held in ("KEY_LEFTCTRL", "KEY_RIGHTCTRL"):
            self.assertEqual(matching_action(zoom, "clockwise", True, frozenset({held}))["key"], "KEY_EQUAL")
        self.assertIn("steps", matching_action(zoom, "clockwise", True, frozenset()))

    def test_window_title_context_replaces_the_application_profile(self):
        self.assertEqual(select_profile(self.compiled, "/usr/share/code/code", "main.PY - Code",
                                        contexts=self.contexts), ("code", {"Run": {"command": "make"}}))
        self.assertEqual(select_profile(self.compiled, "/usr/share/code/code", "README.md - Code",
                                        contexts=self.contexts), ("code", self.compiled["code"]))
        # Only the first characters of a title are searched.
        self.assertEqual(select_profile(self.compiled, "code", "x" * 500 + " python",
                                        contexts=self.contexts)[1], self.compiled["code"])


class ActionWorkerTests(unittest.TestCase):
    def test_actions_run_in_order_and_a_barrier_waits_for_them(self):
        worker = ActionWorker()
        self.addCleanup(worker.close)
        release, ran = threading.Event(), []
        worker.submit(lambda: (release.wait(5), ran.append("first")))
        worker.submit(lambda: ran.append("second"))
        done = worker.barrier()
        self.assertFalse(done.is_set(), "the barrier waits for the blocked action")
        release.set()
        self.assertTrue(done.wait(5))
        self.assertEqual(ran, ["first", "second"])

    def test_a_full_queue_drops_actions_instead_of_blocking_the_touchpad(self):
        worker = ActionWorker(limit=1)
        release = threading.Event()
        self.addCleanup(release.set)
        started = threading.Event()
        worker.submit(lambda: (started.set(), release.wait(5)))
        started.wait(5)
        self.assertTrue(worker.submit(lambda: None))
        with self.assertLogs("asus-dialpad-driver", "WARNING"):
            self.assertFalse(worker.submit(lambda: None))
        # A barrier that cannot be queued does not make its waiter hang.
        with self.assertLogs("asus-dialpad-driver", "WARNING"):
            self.assertTrue(worker.barrier().is_set())


SOURCE = Path(__file__).resolve().parents[1] / "dialpad.py"
DRIVER = compile(ast.Module(body=[
    node for node in ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE)).body
    if isinstance(node, ast.FunctionDef) and node.name in {
        "process_touch_frame", "finish_gesture", "center_action", "rotation_action",
        "gesture_feedback", "gesture_modifiers", "dial_claims", "claimed_geometry",
        "active_function", "group_feedback", "highlight_group_entry", "choose_group_entry",
        "emulate_shortcuts", "run_steps",
    }], type_ignores=[]), str(SOURCE), "exec")
CX, CY = 586, 573


class DriverGroupTests(unittest.TestCase):
    """Groups and macros through the driver's own gesture functions."""

    def setUp(self):
        self.contacts = ContactState()
        self.contacts.synchronized = True
        compiled = compiled_fixture()[0]["code"]
        snapshot = SimpleNamespace(
            prepared=SimpleNamespace(settings={}, modifiers=frozenset()), profile=compiled,
            function_names=("Media", "Zoom"), function_titles=("Media", "Zoom"), function_icons=(None, None),
            geometry=Geometry(CX, CY, 459.5, 182, (4395, 4645, 0, 250)),
        )
        self.jobs = []
        self.tracking_id = 0
        self.now = 0.0
        self.namespace = {
            "runtime": SimpleNamespace(
                contacts=self.contacts, gesture=GestureState(), current=snapshot,
                invalidate_metadata=mock.Mock(), request_metadata=mock.Mock(),
                actions=SimpleNamespace(submit=self.jobs.append)),
            "dialpad": True, "socket_enabled": False, "pressed_keys": frozenset(),
            "activation_time": 1, "default_treshold": 30,
            "socket_send_progress_above_treshold": 120, "multi_app_mode_icons": [None, None],
            "matching_action": matching_action, "select_dial_touch": select_dial_touch,
            "slice_index": slice_index, "scroll_acceleration_multiplier": scroll_acceleration_multiplier,
            "set_touchpad_prop_send_events": mock.Mock(), "request_action_metadata": mock.Mock(),
            "request_ring_metadata": mock.Mock(), "send_to_socket": mock.Mock(),
            "toggle_top_right_icon": mock.Mock(), "execute_command": mock.Mock(),
            "send_key_event": mock.Mock(), "launch_command": mock.Mock(), "sleep": mock.Mock(),
            "are_modifier_keys_pressed": mock.Mock(return_value=True), "passthrough": None,
        }
        exec(DRIVER, self.namespace)
        self.gesture = self.namespace["runtime"].gesture

    def frame(self, *events):
        # One second per frame: turns are slow, so no acceleration.
        self.now += 1.0
        for name, value in events:
            self.contacts.feed(name, value)
        self.contacts.feed("SYN_REPORT", 0)
        self.namespace["process_touch_frame"](self.now)

    def touch(self, *points):
        self.tracking_id += 1
        x, y = points[0]
        self.frame(("ABS_MT_SLOT", 0), ("ABS_MT_TRACKING_ID", self.tracking_id),
                   ("ABS_MT_POSITION_X", x), ("ABS_MT_POSITION_Y", y), ("BTN_TOUCH", 1))
        for x, y in points[1:]:
            self.frame(("ABS_MT_POSITION_X", x), ("ABS_MT_POSITION_Y", y))
        self.frame(("ABS_MT_TRACKING_ID", -1), ("BTN_TOUCH", 0))

    def ring(self, angle):
        return (round(CX + 300 * math.sin(math.radians(angle))), round(CY - 300 * math.cos(math.radians(angle))))

    def turn(self, degrees):
        self.touch(self.ring(200), self.ring(200 + degrees))

    def confirm(self):
        self.touch((CX, CY))

    def test_a_group_opens_a_list_whose_items_are_chosen_used_and_left(self):
        self.touch(self.ring(90))
        self.assertEqual(self.gesture.selected_function, "Media")
        self.confirm()
        self.assertEqual((self.gesture.group, self.gesture.group_index), ("Media", 0))
        self.assertEqual(self.namespace["gesture_feedback"](self.gesture, self.namespace["runtime"].current)["group"],
                         {"title": "Media", "items": ["Volume", "Notify"], "icons": [None, None], "index": 0})

        self.turn(40)
        self.turn(40)
        self.assertEqual((self.gesture.group_index, self.gesture.display_title), (1, "Notify"),
                         "the highlight stops at the last item")
        self.confirm()
        self.namespace["execute_command"].assert_called_once_with("notify-send hi")
        self.assertEqual(self.gesture.group, "Media", "a command item keeps the list open")

        self.turn(-40)
        self.confirm()
        self.assertEqual((self.gesture.group_item, self.gesture.center_activated), ("Volume", True))
        self.turn(40)
        self.assertEqual(self.namespace["send_key_event"].call_args.args[0], "KEY_VOLUMEUP")

        self.confirm()
        self.assertEqual((self.gesture.group, self.gesture.group_item, self.gesture.center_activated),
                         ("Media", None, False), "leaving an item returns to its list")
        self.turn(-40)
        self.assertEqual((self.gesture.group_index, self.gesture.display_title), (-1, "Media"))
        self.confirm()
        self.assertIsNone(self.gesture.group, "back closes the list")
        self.touch(self.ring(270))
        self.assertEqual(self.gesture.selected_function, "Zoom", "the dial selects functions again")

    def test_a_macro_runs_its_steps_in_order_on_the_action_thread(self):
        self.touch(self.ring(270))
        self.confirm()
        self.assertTrue(self.gesture.center_activated)
        send_key_event, sleep, launch = (self.namespace[name] for name in ("send_key_event", "sleep", "launch_command"))
        order = mock.Mock()
        order.attach_mock(send_key_event, "key")
        order.attach_mock(sleep, "sleep")
        order.attach_mock(launch, "command")
        self.turn(40)
        order.assert_not_called()
        self.assertEqual(len(self.jobs), 1, "nothing of the macro runs on the touchpad thread")
        self.jobs.pop()()
        self.assertEqual(order.mock_calls, [
            mock.call.key(["KEY_LEFTCTRL", "KEY_S"], None, 1), mock.call.sleep(0.2),
            mock.call.command("notify-send saved"), mock.call.key(["REL_WHEEL"], [1], 1)])


if __name__ == "__main__":
    unittest.main()
