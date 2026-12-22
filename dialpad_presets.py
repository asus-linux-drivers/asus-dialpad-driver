"""Ready functions, per-application packs, installed applications and AI import.

Portable data and helpers for the layout manager (no Qt, no Linux input). The
functions are layout-document data in this project's schema; their shortcuts
are the applications' own defaults, ported from Turnpad's ``config/presets.py``.
Titles of the library's functions are translated by the caller's ``text``
callback; packs keep the applications' English command names.
"""
from __future__ import annotations

import configparser
import json
import os
from pathlib import Path
import re
import shlex

from dialpad_layout import DIRECTIONS

VOLUME_QUERY = "pactl get-sink-volume @DEFAULT_SINK@ | grep -oP '\\d+%' | head -n 1 | tr -d '%'"
BRIGHTNESS_QUERY = "brightnessctl -m | cut -d, -f4 | tr -d '%'"
KBD_LIGHT_QUERY = "brightnessctl -d '*kbd_backlight' -m | cut -d, -f4 | tr -d '%'"
CTRL, SHIFT, ALT, META = "KEY_LEFTCTRL", "KEY_LEFTSHIFT", "KEY_LEFTALT", "KEY_LEFTMETA"


def _keys(*names):
    return {"key": names[0] if len(names) == 1 else list(names), "trigger": "immediate"}


def _wheel(axis, sign):
    return {"key": [axis, axis + "_HI_RES"], "value": [sign, 120 * sign], "trigger": "immediate"}


def _turn(cw, ccw, *, icon=None, treshold=None, value=None, unit=None):
    """A function that turns: clockwise and counterclockwise actions."""
    function = {"clockwise": [cw], "counterclockwise": [ccw]}
    for key, item in (("icon", icon), ("treshold", treshold), ("value", value), ("unit", unit)):
        if item is not None:
            function[key] = item
    return function


def _tap(action, *, icon=None):
    """An action-only function: confirming it runs its centre action."""
    function = {"center": [{**action, "trigger": "release"}]}
    if icon:
        function["icon"] = icon
    return function


def _command(command, *, icon=None):
    function = {"command": command}
    if icon:
        function["icon"] = icon
    return function


def _sequence(*presses):
    """Keys pressed one after the other (FreeCAD's "V, F"), as a macro."""
    return {"steps": [{"key": press} for press in presses], "trigger": "release"}


# (id, category, builder); the title is the text callback's "presets.functions.<id>".
_LIBRARY = (
    ("volume", "system", lambda: _turn(_keys("KEY_VOLUMEUP"), _keys("KEY_VOLUMEDOWN"), icon="audio-volume-high-symbolic",
                                       treshold=30, value=VOLUME_QUERY, unit="%")),
    ("brightness", "system", lambda: _turn(_keys("KEY_BRIGHTNESSUP"), _keys("KEY_BRIGHTNESSDOWN"),
                                           icon="display-brightness-symbolic", treshold=30,
                                           value=BRIGHTNESS_QUERY, unit="%")),
    ("keyboard_light", "system", lambda: _turn(_keys("KEY_KBDILLUMUP"), _keys("KEY_KBDILLUMDOWN"),
                                               icon="keyboard-brightness-symbolic", treshold=60,
                                               value=KBD_LIGHT_QUERY, unit="%")),
    ("mute", "system", lambda: _tap(_keys("KEY_MUTE"), icon="audio-volume-muted-symbolic")),
    ("microphone", "system", lambda: _tap(_keys("KEY_MICMUTE"), icon="audio-input-microphone-symbolic")),
    ("workspaces", "system", lambda: _turn(_keys(META, "KEY_PAGEDOWN"), _keys(META, "KEY_PAGEUP"),
                                           icon="view-grid-symbolic", treshold=60)),
    ("scroll", "navigation", lambda: _turn(_wheel("REL_WHEEL", -1), _wheel("REL_WHEEL", 1),
                                           icon="object-flip-vertical-symbolic")),
    ("horizontal_scroll", "navigation", lambda: _turn(_wheel("REL_HWHEEL", 1), _wheel("REL_HWHEEL", -1),
                                                      icon="object-flip-horizontal-symbolic")),
    ("zoom", "navigation", lambda: _turn(_keys(CTRL, "KEY_EQUAL"), _keys(CTRL, "KEY_MINUS"),
                                         icon="system-search-symbolic", treshold=45)),
    ("tabs", "navigation", lambda: _turn(_keys(CTRL, "KEY_PAGEDOWN"), _keys(CTRL, "KEY_PAGEUP"),
                                         icon="view-paged-symbolic", treshold=60)),
    ("history", "navigation", lambda: _turn(_keys(ALT, "KEY_RIGHT"), _keys(ALT, "KEY_LEFT"),
                                            icon="go-next-symbolic", treshold=90)),
    ("arrows", "navigation", lambda: _turn(_keys("KEY_RIGHT"), _keys("KEY_LEFT"), icon="go-next-symbolic", treshold=30)),
    ("up_down", "navigation", lambda: _turn(_keys("KEY_DOWN"), _keys("KEY_UP"), icon="go-down-symbolic", treshold=30)),
    ("pages", "navigation", lambda: _turn(_keys("KEY_PAGEDOWN"), _keys("KEY_PAGEUP"), icon="view-paged-symbolic",
                                          treshold=60)),
    ("fullscreen", "navigation", lambda: _tap(_keys("KEY_F11"), icon="view-fullscreen-symbolic")),
    ("tracks", "media", lambda: _turn(_keys("KEY_NEXTSONG"), _keys("KEY_PREVIOUSSONG"),
                                      icon="media-skip-forward-symbolic", treshold=90)),
    ("seek", "media", lambda: _turn(_keys("KEY_RIGHT"), _keys("KEY_LEFT"), icon="media-seek-forward-symbolic",
                                    treshold=30)),
    ("play_pause", "media", lambda: _tap(_keys("KEY_PLAYPAUSE"), icon="media-playback-start-symbolic")),
    ("undo_redo", "editing", lambda: _turn(_keys(CTRL, SHIFT, "KEY_Z"), _keys(CTRL, "KEY_Z"),
                                           icon="edit-undo-symbolic", treshold=45)),
    ("font_size", "editing", lambda: _turn(_keys(CTRL, "KEY_RIGHTBRACE"), _keys(CTRL, "KEY_LEFTBRACE"),
                                           icon="font-x-generic-symbolic", treshold=45)),
    ("copy", "editing", lambda: _tap(_keys(CTRL, "KEY_C"), icon="edit-copy-symbolic")),
    ("cut", "editing", lambda: _tap(_keys(CTRL, "KEY_X"), icon="edit-cut-symbolic")),
    ("paste", "editing", lambda: _tap(_keys(CTRL, "KEY_V"), icon="edit-paste-symbolic")),
    ("select_all", "editing", lambda: _tap(_keys(CTRL, "KEY_A"), icon="edit-select-all-symbolic")),
    ("find", "editing", lambda: _tap(_keys(CTRL, "KEY_F"), icon="edit-find-symbolic")),
    ("save", "editing", lambda: _tap(_keys(CTRL, "KEY_S"), icon="document-save-symbolic")),
    ("brush_size", "creative", lambda: _turn(_keys("KEY_RIGHTBRACE"), _keys("KEY_LEFTBRACE"),
                                             icon="document-edit-symbolic", treshold=20)),
    ("frame", "creative", lambda: _turn(_keys("KEY_RIGHT"), _keys("KEY_LEFT"), icon="media-skip-forward-symbolic",
                                        treshold=15)),
    ("timeline_zoom", "creative", lambda: _turn(_keys(CTRL, "KEY_EQUAL"), _keys(CTRL, "KEY_MINUS"),
                                                icon="zoom-fit-best-symbolic", treshold=45)),
    ("shuttle", "creative", lambda: _turn(_keys("KEY_L"), _keys("KEY_J"), icon="media-seek-forward-symbolic",
                                          treshold=90)),
    ("calculator", "launch", lambda: _command("gnome-calculator || kcalc || galculator",
                                              icon="accessories-calculator-symbolic")),
    ("terminal", "launch", lambda: _command("xdg-terminal-exec || kgx || gnome-terminal || konsole || foot || alacritty",
                                            icon="utilities-terminal-symbolic")),
    ("files", "launch", lambda: _command('xdg-open "$HOME"', icon="folder-symbolic")),
    ("screenshot", "launch", lambda: _tap(_keys("KEY_SYSRQ"), icon="camera-photo-symbolic")),
    ("lock_screen", "launch", lambda: _command("loginctl lock-session", icon="system-lock-screen-symbolic")),
    ("my_script", "launch", lambda: _command("notify-send DialPad 'Edit this command'",
                                             icon="application-x-executable-symbolic")),
)
_GROUPS = (
    ("apps", ("calculator", "terminal", "files", "screenshot", "lock_screen"), "view-list-bullet-symbolic"),
    ("clipboard", ("copy", "cut", "paste", "select_all", "undo_redo"), "edit-paste-symbolic"),
    ("media_controls", ("play_pause", "tracks", "volume", "mute", "microphone"), "media-playback-start-symbolic"),
    ("navigation_group", ("scroll", "pages", "arrows", "tabs", "history"), "object-flip-vertical-symbolic"),
)
LIBRARY_CATEGORIES = ("system", "navigation", "media", "editing", "creative", "launch", "groups")
_BUILDERS = {identifier: builder for identifier, _category, builder in _LIBRARY}


def _english(key, default):
    return default


def library_entries():
    """(id, category) of every library function, in the dialog's order."""
    return [(identifier, category) for identifier, category, _builder in _LIBRARY] + [
        (identifier, "groups") for identifier, _items, _icon in _GROUPS]


def library_function(identifier, text=_english):
    """(title, function) for a library entry; ``text(key, default)`` translates titles.

    A group's items carry the library's functions; a group needs schema 2.
    """
    title = text(f"presets.functions.{identifier}", identifier.replace("_", " ").capitalize())
    for group, items, icon in _GROUPS:
        if group == identifier:
            members = {}
            for item in items:
                item_title, function = library_function(item, text)
                members[item_title] = function
            return title, {"title": title, "icon": icon, "items": members}
    function = _BUILDERS[identifier]()
    return title, {"title": title, **function}


# Packs: (id, application name, rule key, functions). The rule key is matched
# against the lowercased program path and then the window title.
def _pack(*pairs):
    return {title: function for title, function in pairs}


_PACKS = (
    ("gimp", "GIMP", "gimp", lambda: _pack(
        ("Brush size", _turn(_keys(SHIFT, "KEY_RIGHTBRACE"), _keys(SHIFT, "KEY_LEFTBRACE"),
                             icon="document-edit-symbolic", treshold=20)),
        ("Opacity", _turn(_keys(SHIFT, "KEY_DOT"), _keys(SHIFT, "KEY_COMMA"), icon="display-brightness-symbolic",
                          treshold=15)),
        ("Zoom", _turn(_keys("KEY_KPPLUS"), _keys("KEY_KPMINUS"), icon="system-search-symbolic", treshold=30)),
        ("Layers", _turn(_keys("KEY_PAGEDOWN"), _keys("KEY_PAGEUP"), icon="view-list-symbolic", treshold=60)),
        ("Undo / Redo", _turn(_keys(CTRL, "KEY_Y"), _keys(CTRL, "KEY_Z"), icon="edit-undo-symbolic", treshold=45)),
    )),
    ("krita", "Krita", "krita", lambda: _pack(
        ("Brush size", _turn(_keys("KEY_RIGHTBRACE"), _keys("KEY_LEFTBRACE"), icon="document-edit-symbolic",
                             treshold=20)),
        ("Opacity", _turn(_keys("KEY_O"), _keys("KEY_I"), icon="display-brightness-symbolic", treshold=20)),
        ("Zoom", _turn(_keys(CTRL, "KEY_EQUAL"), _keys(CTRL, "KEY_MINUS"), icon="system-search-symbolic",
                       treshold=30)),
        ("Rotate canvas", _turn(_keys(CTRL, "KEY_RIGHTBRACE"), _keys(CTRL, "KEY_LEFTBRACE"),
                                icon="object-rotate-right-symbolic", treshold=30)),
        ("Undo / Redo", _turn(_keys(CTRL, SHIFT, "KEY_Z"), _keys(CTRL, "KEY_Z"), icon="edit-undo-symbolic",
                              treshold=45)),
    )),
    ("inkscape", "Inkscape", "inkscape", lambda: _pack(
        ("Zoom", _turn(_keys("KEY_EQUAL"), _keys("KEY_MINUS"), icon="system-search-symbolic", treshold=30)),
        ("Rotate", _turn(_keys("KEY_RIGHTBRACE"), _keys("KEY_LEFTBRACE"), icon="object-rotate-right-symbolic",
                         treshold=30)),
        ("Scale", _turn(_keys("KEY_DOT"), _keys("KEY_COMMA"), icon="zoom-fit-best-symbolic", treshold=30)),
        ("Arrange", _turn(_keys("KEY_PAGEUP"), _keys("KEY_PAGEDOWN"), icon="view-sort-ascending-symbolic",
                          treshold=60)),
        ("Undo / Redo", _turn(_keys(CTRL, SHIFT, "KEY_Z"), _keys(CTRL, "KEY_Z"), icon="edit-undo-symbolic",
                              treshold=45)),
    )),
    ("darktable", "darktable", "darktable", lambda: _pack(
        ("Zoom", _turn(_keys(CTRL, SHIFT, "KEY_EQUAL"), _keys(CTRL, "KEY_MINUS"), icon="system-search-symbolic",
                       treshold=30)),
        ("Photo", _turn(_keys("KEY_SPACE"), _keys("KEY_BACKSPACE"), icon="image-x-generic-symbolic", treshold=60)),
        ("Rating", _turn(_keys("KEY_5"), _keys("KEY_0"), icon="starred-symbolic", treshold=90)),
        ("Undo / Redo", _turn(_keys(CTRL, "KEY_Y"), _keys(CTRL, "KEY_Z"), icon="edit-undo-symbolic", treshold=45)),
    )),
    ("blender", "Blender", "blender", lambda: _pack(
        ("Frame", _turn(_keys("KEY_RIGHT"), _keys("KEY_LEFT"), icon="media-skip-forward-symbolic", treshold=15)),
        ("Keyframe", _turn(_keys("KEY_DOWN"), _keys("KEY_UP"), icon="starred-symbolic", treshold=45)),
        ("Zoom view", _turn(_keys(CTRL, "KEY_EQUAL"), _keys(CTRL, "KEY_MINUS"), icon="system-search-symbolic",
                            treshold=30)),
        ("View", {"icon": "camera-video-symbolic", "items": _pack(
            ("Orbit", _turn(_keys("KEY_KP6"), _keys("KEY_KP4"), icon="object-rotate-right-symbolic", treshold=20)),
            ("Orbit up / down", _turn(_keys("KEY_KP2"), _keys("KEY_KP8"), icon="object-rotate-right-symbolic",
                                      treshold=20)),
            ("Local view", _tap(_keys("KEY_KPSLASH"), icon="view-reveal-symbolic")),
            ("X-ray", _tap(_keys(ALT, "KEY_Z"), icon="view-reveal-symbolic")),
        )}),
        ("Undo / Redo", _turn(_keys(CTRL, SHIFT, "KEY_Z"), _keys(CTRL, "KEY_Z"), icon="edit-undo-symbolic",
                              treshold=45)),
    )),
    ("freecad", "FreeCAD", "freecad", lambda: _pack(
        ("Zoom", _turn(_keys(CTRL, "KEY_KPPLUS"), _keys(CTRL, "KEY_KPMINUS"), icon="system-search-symbolic",
                       treshold=30)),
        ("Fit all", _tap(_sequence("KEY_V", "KEY_F"), icon="zoom-fit-best-symbolic")),
        ("Fit selection", _tap(_sequence("KEY_V", "KEY_S"), icon="zoom-fit-best-symbolic")),
        ("Undo / Redo", _turn(_keys(CTRL, "KEY_Y"), _keys(CTRL, "KEY_Z"), icon="edit-undo-symbolic", treshold=45)),
    )),
    ("code", "Visual Studio Code", "code", lambda: _pack(
        ("Scroll", _turn(_wheel("REL_WHEEL", -1), _wheel("REL_WHEEL", 1), icon="object-flip-vertical-symbolic")),
        ("Tabs", _turn(_keys(CTRL, "KEY_PAGEDOWN"), _keys(CTRL, "KEY_PAGEUP"), icon="view-paged-symbolic",
                       treshold=60)),
        ("Zoom", _turn(_keys(CTRL, "KEY_EQUAL"), _keys(CTRL, "KEY_MINUS"), icon="system-search-symbolic",
                       treshold=45)),
        ("Go back / forward", _turn(_keys(CTRL, SHIFT, "KEY_MINUS"), _keys(CTRL, ALT, "KEY_MINUS"),
                                    icon="go-next-symbolic", treshold=60)),
        ("Undo / Redo", _turn(_keys(CTRL, SHIFT, "KEY_Z"), _keys(CTRL, "KEY_Z"), icon="edit-undo-symbolic",
                              treshold=45)),
    )),
    ("firefox", "Firefox", "firefox", lambda: _pack(
        ("Scroll", _turn(_wheel("REL_WHEEL", -1), _wheel("REL_WHEEL", 1), icon="object-flip-vertical-symbolic")),
        ("Tabs", _turn(_keys(CTRL, "KEY_PAGEDOWN"), _keys(CTRL, "KEY_PAGEUP"), icon="view-paged-symbolic",
                       treshold=60)),
        ("Zoom", _turn(_keys(CTRL, "KEY_EQUAL"), _keys(CTRL, "KEY_MINUS"), icon="system-search-symbolic",
                       treshold=45)),
        ("Back / Forward", _turn(_keys(ALT, "KEY_RIGHT"), _keys(ALT, "KEY_LEFT"), icon="go-next-symbolic",
                                 treshold=90)),
    )),
)


def pack_entries():
    """(id, application name, rule key) of every pack."""
    return [(identifier, name, rule) for identifier, name, rule, _builder in _PACKS]


def pack_profile(identifier):
    """(rule key, profile) of a pack; profiles with groups need schema 2."""
    for pack, _name, rule, builder in _PACKS:
        if pack == identifier:
            return rule, {title: {"title": title, **function} for title, function in builder().items()}
    raise KeyError(identifier)


def required_schema_version(document) -> int:
    """2 when the document uses a schema 2 feature (contexts, groups, macros, modifier lists)."""
    if document.get("contexts"):
        return 2

    def uses_v2(value):
        if isinstance(value, dict):
            if "items" in value or "steps" in value or isinstance(value.get("modifier"), list):
                return True
            return any(uses_v2(item) for item in value.values())
        if isinstance(value, list):
            return any(uses_v2(item) for item in value)
        return False

    return 2 if uses_v2(document.get("app_shortcuts", {})) else 1


# --- installed applications -------------------------------------------------

def application_dirs(environ=os.environ):
    """XDG application directories, user first."""
    data_home = environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    data_dirs = environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [Path(data_home) / "applications", *(Path(item) / "applications" for item in data_dirs.split(":") if item),
            Path("/var/lib/flatpak/exports/share/applications"),
            Path.home() / ".local/share/flatpak/exports/share/applications"]


def _application_rule(exec_line):
    """Match the executable basename, or the final component of a Flatpak app ID."""
    try:
        words = shlex.split(exec_line)
    except ValueError:
        return None
    words = [word for word in words if not word.startswith("%")]
    while words and (words[0] == "env" or ("=" in words[0] and not words[0].startswith("/"))):
        words.pop(0)
    if words and Path(words[0]).name == "flatpak" and "run" in words:
        for word in words[words.index("run") + 1:]:
            if not word.startswith("-"):
                return word.rsplit(".", 1)[-1].lower()
        return None
    return Path(words[0]).name.lower() if words else None


def installed_applications(directories=None):
    """Visible desktop entries as dicts with name, rule (a matching rule key),
    icon and desktop id; the first directory wins for a desktop id."""
    found = {}
    for directory in directories or application_dirs():
        try:
            paths = sorted(Path(directory).glob("*.desktop"))
        except OSError:
            continue
        for path in paths:
            if path.name in found:
                continue
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, configparser.Error):
                continue
            if not parser.has_section("Desktop Entry"):
                continue
            entry = parser["Desktop Entry"]
            if (entry.get("Type", "Application") != "Application" or entry.get("NoDisplay", "").lower() == "true"
                    or entry.get("Hidden", "").lower() == "true" or not entry.get("Exec")):
                found[path.name] = None
                continue
            rule = _application_rule(entry["Exec"])
            if not rule:
                continue
            found[path.name] = {"name": entry.get("Name", path.stem), "rule": rule,
                                "icon": entry.get("Icon", ""), "desktop_id": path.name}
    return sorted((app for app in found.values() if app), key=lambda app: app["name"].casefold())


# --- AI import ----------------------------------------------------------------

def extract_json(text):
    """The first JSON object in a reply (fenced or not); ValueError without one."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    start = text.find("{")
    if start >= 0:
        candidates.append(text[start:text.rfind("}") + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("No JSON object found")


def shell_commands(document):
    """Every shell command a valid layout can run, as (location, command):
    actions, command-only functions, macro steps and display-value queries."""
    found = []

    def add(path, text):
        if isinstance(text, str) and text:
            found.append((path, text))

    def action(value, path):
        for index, entry in enumerate([value] if isinstance(value, dict) else value or []):
            here = f"{path}[{index}]"
            add(here + ".command", entry.get("command"))
            add(here + ".value", entry.get("value"))
            for number, step in enumerate(entry.get("steps") or []):
                add(f"{here}.steps[{number}].command", step.get("command"))

    def function(value, path):
        for field in ("command", "value"):
            add(f"{path}.{field}", value.get(field))
        for direction in DIRECTIONS:
            if direction in value:
                action(value[direction], f"{path}.{direction}")
        for name, item in (value.get("items") or {}).items():
            function(item, f"{path}.items.{name}")

    def profile(value, path):
        for name, item in value.items():
            if name in DIRECTIONS:
                action(item, f"{path}.{name}")
            else:
                function(item, f"{path}.{name}")

    for rule, value in document.get("app_shortcuts", {}).items():
        profile(value, f"app_shortcuts.{rule}")
    for rule, contexts in document.get("contexts", {}).items():
        for index, context in enumerate(contexts):
            profile(context["profile"], f"contexts.{rule}[{index}].profile")
    return found


def ai_prompt(document, request=""):
    """Instructions for an AI assistant to edit this layout document."""
    return (
        "You edit a layout of the Linux ASUS DialPad driver (asus-dialpad-driver): a touchpad dial whose "
        "rotation and centre press send keys, scroll or run shell commands per application.\n"
        "Reply with only the complete JSON document. Rules:\n"
        "- Keep schema_version (use 2 for groups, macros, modifier lists or contexts) and keep geometry unchanged.\n"
        "- app_shortcuts maps a lowercase rule (matched in the program path, then the window title; 'none' is the "
        "fallback) to a profile. In a profile, 'center', 'clockwise' and 'counterclockwise' hold actions; every other "
        "key is a named function with its own title, icon (freedesktop icon name), actions and optional 'command'.\n"
        "- An action: {'key': 'KEY_X' or ['KEY_LEFTCTRL', 'KEY_X'] (Linux input event names), 'trigger': "
        "'immediate' for rotation, optional 'modifier' (a key name or a list of alternatives), 'title'}. Scrolling: "
        "{'key': ['REL_WHEEL', 'REL_WHEEL_HI_RES'], 'value': [1, 120], 'trigger': 'immediate'}. A macro: "
        "{'steps': [{'key': ...}, {'wait': 0.2}, {'command': '...'}]}.\n"
        "- A group is a function with 'items' (functions, one level). 'contexts' maps a rule to "
        "[{'name', 'title': 'part|other part', 'profile'}] used while the window title contains a part.\n"
        "- Shell commands run as the user; use only what the request needs.\n\n"
        "The current document:\n" + json.dumps(document, ensure_ascii=False, indent=2)
        + "\n\nMy request: " + request
    )
