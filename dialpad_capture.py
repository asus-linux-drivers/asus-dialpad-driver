"""Key capture and macro recording logic, without a toolkit or device access.

Raw key events are ``(event name, value, seconds)`` with value 1 = down,
0 = up and 2 = auto-repeat, as the Linux adapter's ``KeyboardReader`` reports
them. ``combination()`` turns the first pressed shortcut into an action's
``key`` list and ``convert()`` turns a recording into macro steps. Ported from
Turnpad's ``config_app/recorder.py``.
"""
from __future__ import annotations

# A pause longer than this between two key presses becomes a wait step.
PAUSE_THRESHOLD = 0.25
# The longest recorded wait; longer pauses are shortened to it.
PAUSE_MAX = 10.0
# A recording stops by itself after this long without a key.
IDLE_STOP_SECONDS = 10
MODIFIER_KEYS = (
    "KEY_LEFTCTRL", "KEY_RIGHTCTRL", "KEY_LEFTSHIFT", "KEY_RIGHTSHIFT",
    "KEY_LEFTALT", "KEY_RIGHTALT", "KEY_LEFTMETA", "KEY_RIGHTMETA",
)
# Either side's key, for a modifier condition that accepts both.
MODIFIER_PAIRS = {
    "ctrl": ("KEY_LEFTCTRL", "KEY_RIGHTCTRL"),
    "shift": ("KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"),
    "alt": ("KEY_LEFTALT", "KEY_RIGHTALT"),
    "meta": ("KEY_LEFTMETA", "KEY_RIGHTMETA"),
}


def _keyboard_key(name) -> bool:
    return isinstance(name, str) and name.startswith("KEY_") and name != "KEY_RESERVED"


def combination(events):
    """The first shortcut in ``events``: [held modifiers in press order, key].

    A modifier pressed and released on its own is a shortcut by itself (all
    modifiers that were held together). None until a shortcut is complete.
    """
    held = []
    peak = []
    for name, value, _seconds in events:
        if not _keyboard_key(name) or value == 2:
            continue
        if value == 1:
            if name in MODIFIER_KEYS:
                if name not in held:
                    held.append(name)
                    peak = list(held) if len(held) > len(peak) else peak
                continue
            return [*held, name]
        if name in held:
            held.remove(name)
            if not held and peak:
                return peak
    return None


def convert(events, keep_pauses=False, pause_threshold=PAUSE_THRESHOLD):
    """Macro steps for recorded key ``events``.

    A key going down with modifiers held is one step ``{"key": [modifiers, key]}``
    with the modifiers in the order they were pressed. Auto-repeat, a key that
    is already down, modifiers on their own and non-keyboard events are
    ignored. With ``keep_pauses`` a gap longer than ``pause_threshold`` between
    the release of one key and the next press becomes ``{"wait": seconds}``.
    """
    steps = []
    down = set()
    modifiers = []
    last_key = None
    last_end = None
    for name, value, seconds in events:
        if not _keyboard_key(name) or value == 2:
            continue
        if value == 0:
            down.discard(name)
            if name in modifiers:
                modifiers.remove(name)
            if name == last_key:
                last_end = seconds
            continue
        if value != 1 or name in down:
            continue
        down.add(name)
        if name in MODIFIER_KEYS:
            modifiers.append(name)
            continue
        if keep_pauses and steps and last_end is not None and seconds - last_end > pause_threshold:
            steps.append({"wait": round(min(seconds - last_end, PAUSE_MAX), 2)})
        keys = [*modifiers, name]
        steps.append({"key": keys if len(keys) > 1 else name})
        last_key = name
        last_end = seconds
    return steps


def describe_keys(keys) -> str:
    """"Ctrl + Shift + Z" for ["KEY_LEFTCTRL", "KEY_LEFTSHIFT", "KEY_Z"]."""
    names = [keys] if isinstance(keys, str) else list(keys or ())
    shown = []
    for name in names:
        text = str(name)
        for prefix in ("KEY_", "BTN_", "REL_"):
            if text.startswith(prefix):
                text = text[len(prefix):]
                break
        for side in ("LEFT", "RIGHT"):
            if text.startswith(side) and text[len(side):] in ("CTRL", "SHIFT", "ALT", "META"):
                text = text[len(side):]
        shown.append(text.capitalize() if len(text) > 1 else text)
    return " + ".join(shown)
