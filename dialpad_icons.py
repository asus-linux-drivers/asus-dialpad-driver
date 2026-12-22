"""Icons for functions without one of their own, and the icon picker's choices.

Function names map to freedesktop/Adwaita symbolic icon names; the first rule
whose word appears in the (lowercased) name wins. Ported from Turnpad's
``config/labels.py``.
"""
from __future__ import annotations

ICON_RULES = (
    (("terminal", "console"), "utilities-terminal"),
    (("calculator",), "accessories-calculator"),
    (("screenshot",), "camera-photo"),
    (("lock screen",), "system-lock-screen"),
    (("folder",), "folder"),
    (("browser",), "web-browser"),
    (("record",), "media-record"),
    (("stream",), "network-transmit"),
    (("pause",), "media-playback-pause"),
    (("mic",), "audio-input-microphone"),
    (("replay", "save"), "document-save"),
    (("point", "cut", "split", "clip", "snap"), "edit-cut"),
    (("layer",), "view-list"),
    (("keyframe",), "starred"),
    (("arrange", "order"), "view-sort-ascending"),
    (("cursor",), "go-next"),
    (("mirror",), "object-flip-horizontal"),
    (("mute",), "audio-volume-muted"),
    (("volume", "audio", "sound"), "audio-volume-high"),
    (("keyboard",), "keyboard-brightness"),
    (("bright", "exposure", "light"), "display-brightness"),
    (("horizontal",), "object-flip-horizontal"),
    (("scroll",), "object-flip-vertical"),
    (("timeline",), "zoom-fit-best"),
    (("zoom",), "system-search"),
    (("undo", "history", "edit"), "edit-undo"),
    (("redo",), "edit-redo"),
    (("seek", "shuttle"), "media-seek-forward"),
    (("frame",), "media-skip-forward"),
    (("media", "track", "play", "music"), "media-playback-start"),
    (("workspace",), "view-grid"),
    (("tab",), "view-paged"),
    (("back", "forward", "arrow"), "go-next"),
    (("brush", "opacity", "paint", "draw"), "document-edit"),
    (("rotate",), "object-rotate-right"),
    (("scale",), "zoom-fit-best"),
    (("photo", "image"), "image-x-generic"),
    (("rating", "star"), "starred"),
    (("label", "colour", "color"), "color-select"),
    (("font", "text"), "font-x-generic"),
    (("notif",), "preferences-system-notifications"),
)
DEFAULT_ICON = "input-dialpad-symbolic"
# A group without an icon of its own shows a list.
GROUP_ICON = "view-list-bullet-symbolic"
BACK_ICON = "go-previous-symbolic"

# Offered by the icon picker; all exist in Adwaita (with the -symbolic suffix).
ICON_CHOICES = (
    "audio-volume-high", "audio-volume-muted", "audio-input-microphone", "display-brightness",
    "keyboard-brightness", "media-playback-start", "media-playback-pause", "media-skip-forward",
    "media-seek-forward", "media-record", "system-search", "zoom-fit-best", "edit-undo", "edit-redo",
    "edit-cut", "edit-copy", "edit-paste", "document-save", "document-edit", "view-list", "view-grid",
    "view-paged", "go-next", "go-previous", "object-rotate-right", "object-flip-horizontal",
    "image-x-generic", "camera-photo", "color-select", "font-x-generic", "starred",
    "utilities-terminal", "accessories-calculator", "folder", "system-lock-screen",
    "application-x-executable", "web-browser", "mail-unread", "input-keyboard", "input-gaming",
    "preferences-system", "network-wireless", "bluetooth-active", "night-light", "weather-clear",
    "face-smile", "input-dialpad",
)


def icon_for_title(title: str | None) -> str:
    name = (title or "").lower()
    for words, icon in ICON_RULES:
        if any(word in name for word in words):
            return f"{icon}-symbolic"
    return DEFAULT_ICON
