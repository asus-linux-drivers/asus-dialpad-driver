"""Ready functions, AI import checks, installed applications, key capture and
keyboard reading: the manager's logic that needs no Qt."""

import json
from pathlib import Path
import struct
import tempfile
import types
import unittest

from dialpad_capture import PAUSE_MAX, combination, convert, describe_keys
from dialpad_layout import normalize_document
from dialpad_layout_linux import KeyboardReader, suggest_layout, typing_keyboards
from dialpad_presets import (
    ai_prompt, extract_json, installed_applications, library_entries, library_function,
    pack_entries, pack_profile, required_schema_version, shell_commands,
)


def document(profile=None, **extra):
    return {
        "schema_version": 1,
        "geometry": {"top_right_icon_width": 10, "top_right_icon_height": 10, "circle_diameter": 80,
                     "center_button_diameter": 20, "circle_center_x": 50, "circle_center_y": 50},
        "app_shortcuts": {"none": profile or {}},
        **extra,
    }


class PresetTests(unittest.TestCase):
    def test_every_library_function_and_pack_validates_needing_schema_2_only_for_groups(self):
        for identifier, category in library_entries():
            with self.subTest(function=identifier):
                title, function = library_function(identifier)
                candidate = document({title: function})
                candidate["schema_version"] = required_schema_version(candidate)
                self.assertEqual(candidate["schema_version"], 2 if category == "groups" else 1)
                normalize_document(candidate)
        for identifier, _name, rule in pack_entries():
            with self.subTest(pack=identifier):
                pack_rule, profile = pack_profile(identifier)
                self.assertEqual(pack_rule, rule)
                candidate = document()
                candidate["app_shortcuts"][rule] = profile
                candidate["schema_version"] = required_schema_version(candidate)
                normalize_document(candidate)

    def test_library_titles_come_from_the_translation_callback(self):
        title, function = library_function("media_controls", lambda key, default: key.rsplit(".", 1)[1].upper())
        self.assertEqual(title, "MEDIA_CONTROLS")
        self.assertEqual(function["title"], title)
        self.assertIn("PLAY_PAUSE", function["items"])
        self.assertEqual(function["items"]["PLAY_PAUSE"]["title"], "PLAY_PAUSE")

    def test_schema_2_is_required_by_each_new_feature(self):
        self.assertEqual(required_schema_version(document({"center": {"key": "KEY_A"}})), 1)
        for profile in ({"center": {"steps": [{"wait": 0.1}]}},
                        {"center": [{"key": "KEY_A", "modifier": ["KEY_LEFTCTRL", "KEY_RIGHTCTRL"]}]},
                        {"Group": {"items": {"One": {}}}}):
            with self.subTest(profile=profile):
                self.assertEqual(required_schema_version(document(profile)), 2)
        contexts = {"none": [{"title": "Edit", "profile": {}}]}
        self.assertEqual(required_schema_version(document(contexts=contexts)), 2)

    def test_shell_commands_lists_every_executable_field_of_a_valid_layout(self):
        candidate = document({
            "center": [{"key": "KEY_A", "command": "action-command"}, {"key": "KEY_B"}],
            "Volume": {"command": "function-command", "value": "value-query",
                       "clockwise": {"steps": [{"key": "KEY_C"}, {"command": "step-command"}]}},
            "Group": {"items": {"Item": {"command": "item-command", "center": {"command": ""}}}},
        }, contexts={"none": [{"title": "Edit", "profile": {"Tool": {"command": "context-command"}}}]})
        candidate["schema_version"] = 2
        normalize_document(candidate)
        self.assertEqual(shell_commands(candidate), [
            ("app_shortcuts.none.center[0].command", "action-command"),
            ("app_shortcuts.none.Volume.command", "function-command"),
            ("app_shortcuts.none.Volume.value", "value-query"),
            ("app_shortcuts.none.Volume.clockwise[0].steps[1].command", "step-command"),
            ("app_shortcuts.none.Group.items.Item.command", "item-command"),
            ("contexts.none[0].profile.Tool.command", "context-command"),
        ])

    def test_extract_json_reads_fenced_or_embedded_objects_only(self):
        value = {"schema_version": 2, "nested": {"a": [1]}}
        self.assertEqual(extract_json("Here:\n```json\n" + json.dumps(value) + "\n```\nDone."), value)
        self.assertEqual(extract_json("Sure! " + json.dumps(value) + " Enjoy."), value)
        for text in ("no json here", "[1, 2]", "{broken"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                extract_json(text)

    def test_ai_prompt_carries_the_document_and_request(self):
        prompt = ai_prompt(document({"Zoom": {"title": "缩放"}}), "add Krita")
        self.assertIn('"缩放"', prompt)
        self.assertTrue(prompt.endswith("add Krita"))

    def test_installed_applications_follow_desktop_entry_rules(self):
        with tempfile.TemporaryDirectory() as root:
            user, system = Path(root, "user"), Path(root, "system")
            user.mkdir()
            system.mkdir()

            def entry(directory, name, **fields):
                lines = ["[Desktop Entry]"] + [f"{key}={value}" for key, value in fields.items()]
                (directory / name).write_text("\n".join(lines) + "\n", encoding="utf-8")

            entry(system, "org.gimp.GIMP.desktop", Type="Application", Name="GNU Image Manipulation Program",
                  Exec="flatpak run --branch=stable org.gimp.GIMP %U", Icon="org.gimp.GIMP")
            entry(system, "code.desktop", Name="Visual Studio Code", Exec="env GDK_BACKEND=x11 /usr/share/code/code %F")
            entry(system, "gimp.desktop", Name="GIMP", Exec="gimp-2.10 %U")
            entry(system, "hidden.desktop", Name="Shadowed", Exec="shadowed")
            entry(user, "hidden.desktop", Name="Shadowed", Exec="shadowed", Hidden="true")
            entry(system, "tool.desktop", Name="Helper", Exec="helper", NoDisplay="true")
            entry(system, "link.desktop", Type="Link", Name="Link", URL="https://example.invalid")
            (system / "broken.desktop").write_text("not an ini file", encoding="utf-8")
            applications = installed_applications([user, system])
        self.assertEqual([(app["name"], app["rule"]) for app in applications],
                         [("GIMP", "gimp-2.10"), ("GNU Image Manipulation Program", "gimp"),
                          ("Visual Studio Code", "code")])
        self.assertEqual(applications[1]["icon"], "org.gimp.GIMP")


class CaptureTests(unittest.TestCase):
    def test_combination_keeps_held_modifiers_in_press_order(self):
        events = [("KEY_LEFTSHIFT", 1, 0.0), ("KEY_LEFTCTRL", 1, 0.1), ("KEY_LEFTCTRL", 2, 0.2),
                  ("BTN_LEFT", 1, 0.25), ("KEY_Z", 1, 0.3)]
        self.assertEqual(combination(events), ["KEY_LEFTSHIFT", "KEY_LEFTCTRL", "KEY_Z"])
        self.assertIsNone(combination(events[:4]))

    def test_modifiers_alone_are_a_shortcut_once_all_are_released(self):
        self.assertEqual(combination([("KEY_LEFTMETA", 1, 0), ("KEY_LEFTMETA", 0, 1)]), ["KEY_LEFTMETA"])
        events = [("KEY_LEFTCTRL", 1, 0), ("KEY_LEFTALT", 1, 1), ("KEY_LEFTALT", 0, 2)]
        self.assertIsNone(combination(events))
        self.assertEqual(combination(events + [("KEY_LEFTCTRL", 0, 3)]), ["KEY_LEFTCTRL", "KEY_LEFTALT"])

    def test_convert_makes_shortcut_steps_and_optional_capped_pauses(self):
        events = [
            ("KEY_LEFTCTRL", 1, 0.0), ("KEY_C", 1, 0.1), ("KEY_C", 2, 0.2), ("KEY_C", 0, 0.3),
            ("KEY_LEFTCTRL", 0, 0.4), ("KEY_V", 1, 0.9), ("KEY_V", 1, 0.95), ("KEY_V", 0, 1.0),
            ("BTN_LEFT", 1, 1.1), ("KEY_ENTER", 1, 100.0), ("KEY_ENTER", 0, 100.1),
        ]
        self.assertEqual(convert(events), [{"key": ["KEY_LEFTCTRL", "KEY_C"]}, {"key": "KEY_V"}, {"key": "KEY_ENTER"}])
        self.assertEqual(convert(events, keep_pauses=True), [
            {"key": ["KEY_LEFTCTRL", "KEY_C"]}, {"wait": 0.6}, {"key": "KEY_V"}, {"wait": PAUSE_MAX},
            {"key": "KEY_ENTER"},
        ])

    def test_describe_keys_drops_prefixes_and_sides(self):
        self.assertEqual(describe_keys(["KEY_RIGHTCTRL", "KEY_LEFTSHIFT", "KEY_Z"]), "Ctrl + Shift + Z")
        self.assertEqual(describe_keys("REL_WHEEL"), "Wheel")


def devices_block(event, name, codes, sysfs="/devices/platform/i8042/serio0/input/input3"):
    word_bits = struct.calcsize("L") * 8
    bits = sum(1 << code for code in codes)
    words = []
    while bits:
        words.insert(0, format(bits & ((1 << word_bits) - 1), "x"))
        bits >>= word_bits
    return (f'I: Bus=0011 Vendor=0001 Product=0001 Version=ab41\nN: Name="{name}"\n'
            f"S: Sysfs={sysfs}\nH: Handlers=sysrq kbd event{event} leds\nB: KEY={' '.join(words)}\n")


TYPING = (30, 44, 57, 29, 42, 56)


class LinuxInputTests(unittest.TestCase):
    def test_typing_keyboards_skip_injected_and_partial_devices(self):
        devices = "\n".join([
            devices_block(3, "AT Translated Set 2 keyboard", TYPING + (100,)),
            devices_block(9, "ASUS DialPad", TYPING, sysfs="/devices/virtual/input/input30"),
            devices_block(12, "Power Button", (116,)),
            devices_block(21, "Bluetooth Keyboard", TYPING, sysfs="/devices/virtual/misc/uhid/0005:1/input/input40"),
        ])
        self.assertEqual(typing_keyboards(devices), [("3", "AT Translated Set 2 keyboard"),
                                                     ("21", "Bluetooth Keyboard")])

    def test_layout_suggestion_prefers_laptop_name_then_product_then_touchpad(self):
        devices = 'N: Name="ASCP1A01:00 093A:3014 Touchpad"\n'
        table = ("Vendor ID,Product ID,Driver,Base layout,Laptop,Event count\n"
                 "093A,3014,ASCP,proartp16,Other laptop,3\n"
                 "093A,3014,ASCP,zenbookpro14,Another laptop,9\n"
                 "04F3,31B9,ELAN,asusvivobook16x,ProArt P16 H7606WP_H7606WP,2\n"
                 "04F3,31B9,ELAN,proartp16,ProArt P16 H7606WP_H7606WP,5\n")
        product = "ProArt P16 H7606WP_H7606WP"
        self.assertEqual(suggest_layout(product, devices, "H7606WP=asusvivobook16x\n", table), "asusvivobook16x")
        self.assertEqual(suggest_layout(product, devices, "", table), "proartp16")
        self.assertEqual(suggest_layout("Unknown laptop", devices, "", table), "zenbookpro14")
        self.assertIsNone(suggest_layout("Unknown laptop", "", "", table))
        self.assertIsNone(suggest_layout("Unknown", devices, "", "093A,3014,ASCP,none,Unknown,4\n"))
        # A layout measured for this touchpad replaces the one its laptop shares with other touchpads.
        measured = {"proartp16", "proartp16-3014", "zenbookpro14-0234"}
        self.assertEqual(suggest_layout(product, devices, "", table, measured), "proartp16-3014")
        self.assertEqual(suggest_layout("Unknown laptop", devices, "", table, measured), "zenbookpro14")
        other = 'N: Name="ASCF1A00:00 2808:0234 Touchpad"\n'
        self.assertEqual(suggest_layout(product, other, "", table, measured), "proartp16")

    def test_keyboard_reader_reads_key_events_without_grabbing(self):
        class Event:
            def __init__(self, kind, name, value):
                self.kind, self.code, self.value = kind, types.SimpleNamespace(name=name), value
                self.sec, self.usec = 10, 500000

            def matches(self, kind):
                return self.kind is kind

        ev_key, ev_syn = object(), object()

        class Device:
            opened = []

            def __init__(self, handle):
                self.handle = handle
                Device.opened.append(self)

            def events(self):
                yield Event(ev_key, "KEY_A", 1)
                yield Event(ev_syn, "SYN_REPORT", 0)
                raise module.EventsDroppedException()

            def grab(self):
                raise AssertionError("keyboards must never be grabbed")

        module = types.SimpleNamespace(EV_KEY=ev_key, Device=Device,
                                       EventsDroppedException=type("Dropped", (Exception,), {}))
        with tempfile.TemporaryDirectory() as root:
            devices = Path(root, "devices")
            devices.write_text(devices_block(1, "Keyboard", TYPING) + "\n" + devices_block(2, "Gone", TYPING))
            Path(root, "event1").write_bytes(b"")
            reader = KeyboardReader(devices, root, libevdev_module=module)
            self.assertEqual(reader.open(), 1)
            [fd] = reader.fds()
            self.assertEqual(reader.read(fd), [("KEY_A", 1, 10.5)])
            self.assertEqual(reader.read(fd + 1000), [])
            reader.close()
            self.assertEqual(reader.fds(), [])
            self.assertTrue(Device.opened[0].handle.closed)


if __name__ == "__main__":
    unittest.main()
