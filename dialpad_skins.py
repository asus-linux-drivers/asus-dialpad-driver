"""Skins of the floating DialPad overlay, without any toolkit.

Built-in skins live in ``dialpad_skins.json`` next to this module; each
``<config_dir>/skins/<id>.json`` adds or replaces one. A skin may name a
``base`` skin and leave out what it shares with it. Ported from Turnpad's
``config/skins.py``; ``resolve_skin()`` always returns a complete skin, so a
partial or broken file still paints.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import tempfile

BUILTIN_SKINS_FILE = Path(__file__).resolve().parent / "dialpad_skins.json"
DEFAULT_SKIN = "glass"
DEFAULT_ACCENT = (0.906, 0.725, 0.553, 1.0)
MENU_STYLES = ("bubbles", "segments")
DIAL_SHAPES = ("circle", "square", "octagon", "knurled", "scalloped", "custom")
TILE_SHAPES = ("circle", "square", "diamond", "hexagon")
TILE_SIZE_MIN, TILE_SIZE_MAX = 0.75, 1.25
OUTLINE_POINTS_MIN, OUTLINE_POINTS_MAX = 3, 24
OUTLINE_RADIUS_MIN = 0.5
# Points may reach the corners of the dial's square (half its width is
# OUTLINE_BOX times the radius), so a full-size square fits.
OUTLINE_BOX = 1.08
# Every colour a skin can set, in the order an editor shows them; "shadow" is
# an opacity from 0 to 1.
PALETTE_KEYS = (
    "surfaceTop", "surfaceBottom", "rim", "bubble", "segment", "freeSlot", "track", "detent",
    "centerTop", "centerBottom", "text", "muted", "icon", "iconOnColor", "pointer", "shadow",
)
COLOR_KEYS = tuple(key for key in PALETTE_KEYS if key != "shadow")
# A background picture is a PNG next to the skin file, named plainly.
IMAGE_NAME = re.compile(r"^[\w.-]+\.png$", re.IGNORECASE)
SKIN_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
# Loaders note each skin file's directory here; never saved.
DIR_KEY = "__dir"

FALLBACK_SKIN = {
    "name": "Dark glass",
    "menu": "bubbles",
    "shape": "circle",
    "tile": "circle",
    "tileSize": 1,
    "palette": {
        "surfaceTop": [0.17, 0.175, 0.205, 0.97],
        "surfaceBottom": [0.085, 0.09, 0.105, 0.97],
        "rim": [1, 1, 1, 0.09],
        "bubble": [1, 1, 1, 0.07],
        "segment": [1, 1, 1, 0.06],
        "freeSlot": [1, 1, 1, 0.14],
        "track": [1, 1, 1, 0.08],
        "detent": [1, 1, 1, 0.16],
        "centerTop": [0.205, 0.21, 0.245, 1],
        "centerBottom": [0.125, 0.13, 0.15, 1],
        "text": [0.96, 0.95, 0.93, 1],
        "muted": [0.70, 0.69, 0.67, 1],
        "icon": [0.86, 0.85, 0.83, 0.85],
        "iconOnColor": [0.08, 0.08, 0.09, 1],
        "pointer": [1, 1, 1, 0.95],
        "shadow": 0.45,
    },
}

_HEX = re.compile(r"^#?([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")


def parse_color(value, fallback):
    """[r, g, b(, a)] with 0–1 channels or "#rrggbb(aa)" → (r, g, b, a)."""
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            channels = [max(0.0, min(1.0, float(channel))) for channel in value[:4]]
        except (TypeError, ValueError):
            return tuple(fallback)
        if any(channel != channel for channel in channels):
            return tuple(fallback)
        if len(channels) == 3:
            channels.append(1.0)
        return tuple(channels)
    match = _HEX.match(str(value if value is not None else "").strip())
    if not match:
        return tuple(fallback)
    number = int(match.group(1), 16)
    alpha = int(match.group(2), 16) / 255 if match.group(2) else 1.0
    return ((number >> 16 & 255) / 255, (number >> 8 & 255) / 255, (number & 255) / 255, alpha)


def color_to_hex(color) -> str:
    """(r, g, b, a) → "#rrggbb", or "#rrggbbaa" when not opaque."""
    red, green, blue, alpha = (round(max(0.0, min(1.0, channel)) * 255) for channel in color)
    text = f"#{red:02x}{green:02x}{blue:02x}"
    return text if alpha == 255 else f"{text}{alpha:02x}"


def skins_dir(config_dir) -> Path:
    return Path(config_dir) / "skins"


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def builtin_skins() -> dict:
    skins = _read(BUILTIN_SKINS_FILE)
    if not isinstance(skins, dict):
        return {DEFAULT_SKIN: dict(FALLBACK_SKIN)}
    return {key: {**skin, DIR_KEY: str(BUILTIN_SKINS_FILE.parent)}
            for key, skin in skins.items() if isinstance(skin, dict)}


def user_skins(config_dir) -> dict:
    directory = skins_dir(config_dir)
    skins = {}
    if not directory.is_dir():
        return skins
    for path in sorted(directory.glob("*.json")):
        skin = _read(path)
        if isinstance(skin, dict) and SKIN_ID.match(path.stem):
            skins[path.stem] = {**skin, DIR_KEY: str(directory)}
    return skins


def load_skins(config_dir=None) -> dict:
    """Built-in skins followed by the user's; a user file wins on the same id."""
    skins = builtin_skins()
    if config_dir is not None:
        skins.update(user_skins(config_dir))
    return skins


def is_builtin(skin_id: str) -> bool:
    return skin_id in builtin_skins()


def without_private_keys(skin: dict) -> dict:
    """The skin as it is saved: no loader notes such as its directory."""
    return {key: value for key, value in skin.items() if not str(key).startswith("__")}


def outline_limit(index: int, count: int) -> float:
    """Farthest a point at this position may go, as a fraction of the radius."""
    angle = index / count * 2 * math.pi - math.pi / 2
    return min(1.5, OUTLINE_BOX / max(abs(math.cos(angle)), abs(math.sin(angle))))


def resample_outline(points: list[float], count: int) -> list[float]:
    """The same outline with another number of points (linear in angle)."""
    count = max(OUTLINE_POINTS_MIN, min(OUTLINE_POINTS_MAX, count))
    source = len(points)
    result = []
    for index in range(count):
        position = index / count * source
        left = int(position) % source
        right = (left + 1) % source
        weight = position - int(position)
        result.append(round(points[left] * (1 - weight) + points[right] * weight, 2))
    return result


def mirror_index(index: int, count: int) -> int:
    """The point mirrored across the vertical axis through the top point."""
    return (count - index) % count


# Distances snap to this fraction of the radius while a handle is dragged.
OUTLINE_SNAP = 0.05
# Starting shapes of the outline editor: (id, points clockwise from the top, smooth).
OUTLINE_PRESETS = (
    ("circle", [1.0] * 12, True),
    ("square", [1.0, 1.41] * 4, False),
    ("hexagon", [1.0] * 6, False),
    ("star", [1.0, 0.62] * 5, False),
    ("flower", [1.0, 0.84] * 6, True),
)


def drag_outline(points: list[float], index: int, fraction: float, mirror: bool = True) -> list[float]:
    """The outline after moving one point along its spoke to ``fraction`` of the
    radius: snapped, kept inside its limits, and mirrored when asked."""
    count = len(points)
    fraction = round(fraction / OUTLINE_SNAP) * OUTLINE_SNAP
    fraction = round(max(OUTLINE_RADIUS_MIN, min(outline_limit(index, count), fraction)), 2)
    result = list(points)
    result[index] = fraction
    if mirror:
        result[mirror_index(index, count)] = fraction
    return result


def resolve_outline(outline) -> dict | None:
    """{"points": [radius fractions clockwise from the top], "smooth": bool} or None."""
    if not isinstance(outline, dict) or not isinstance(outline.get("points"), list):
        return None
    try:
        points = [float(point) for point in outline["points"]]
    except (TypeError, ValueError):
        return None
    if not OUTLINE_POINTS_MIN <= len(points) <= OUTLINE_POINTS_MAX or any(point != point for point in points):
        return None
    return {
        "points": [max(OUTLINE_RADIUS_MIN, min(outline_limit(index, len(points)), point))
                   for index, point in enumerate(points)],
        "smooth": outline.get("smooth") is not False,
    }


def resolve_skin(skins: dict, skin_id: str) -> dict:
    """{"menu", "shape", "tile", "tileSize", "outline", "background", "accent",
    "palette": {key: (r, g, b, a) | shadow float}}, following "base" links."""
    chain = []
    current = skins.get(skin_id) or skins.get(DEFAULT_SKIN)
    while isinstance(current, dict) and current not in chain and len(chain) < 8:
        chain.insert(0, current)
        current = skins.get(current.get("base"))

    menu, shape = FALLBACK_SKIN["menu"], FALLBACK_SKIN["shape"]
    tile, tile_size = FALLBACK_SKIN["tile"], FALLBACK_SKIN["tileSize"]
    outline = background = None
    accent = DEFAULT_ACCENT
    palette = {key: (value if key == "shadow" else parse_color(value, (1, 1, 1, 1)))
               for key, value in FALLBACK_SKIN["palette"].items()}
    for skin in chain:
        if skin.get("menu") in MENU_STYLES:
            menu = skin["menu"]
        if skin.get("shape") in DIAL_SHAPES:
            shape = skin["shape"]
        if skin.get("tile") in TILE_SHAPES:
            tile = skin["tile"]
        if isinstance(skin.get("tileSize"), (int, float)) and not isinstance(skin.get("tileSize"), bool):
            tile_size = max(TILE_SIZE_MIN, min(TILE_SIZE_MAX, float(skin["tileSize"])))
        if "accent" in skin:
            accent = parse_color(skin["accent"], accent)
        outline = resolve_outline(skin.get("outline")) or outline
        if "background" in skin and skin["background"] is None:
            background = None
        elif isinstance(skin.get("background"), dict) and skin.get(DIR_KEY):
            image = str(skin["background"].get("image") or "")
            if IMAGE_NAME.match(image):
                try:
                    opacity = max(0.0, min(1.0, float(skin["background"].get("opacity", 1))))
                except (TypeError, ValueError):
                    opacity = 1.0
                background = {"path": str(Path(skin[DIR_KEY]) / image), "opacity": opacity}
        colours = skin.get("palette") if isinstance(skin.get("palette"), dict) else {}
        for key in palette:
            if key not in colours:
                continue
            if key == "shadow":
                try:
                    shadow = float(colours["shadow"])
                except (TypeError, ValueError):
                    continue
                if shadow == shadow:
                    palette["shadow"] = max(0.0, min(1.0, shadow))
            else:
                palette[key] = parse_color(colours[key], palette[key])
    if shape == "custom" and outline is None:
        shape = "circle"
    return {"menu": menu, "shape": shape, "tile": tile, "tileSize": tile_size, "outline": outline,
            "background": background, "accent": accent, "palette": palette}


def skin_payload(resolved: dict) -> dict:
    """A resolved skin as JSON data (colours as lists); resolve_skin() reads it back."""
    return {
        **{key: resolved[key] for key in ("menu", "shape", "tile", "tileSize", "outline", "background")},
        "accent": list(resolved["accent"]),
        "palette": {key: value if key == "shadow" else list(value) for key, value in resolved["palette"].items()},
    }


def skin_name(skins: dict, skin_id: str) -> str:
    skin = skins.get(skin_id)
    return str(skin.get("name") or skin_id) if isinstance(skin, dict) else skin_id


def skin_from_payload(payload) -> dict:
    """The skin an overlay received (``skin_payload()``), checked like a skin file."""
    if not isinstance(payload, dict):
        return resolve_skin(builtin_skins(), DEFAULT_SKIN)
    skin = {key: payload[key] for key in ("menu", "shape", "tile", "tileSize", "outline", "accent", "palette")
            if key in payload}
    resolved = resolve_skin({"received": skin}, "received")
    background = payload.get("background")
    if isinstance(background, dict) and isinstance(background.get("path"), str):
        try:
            opacity = max(0.0, min(1.0, float(background.get("opacity", 1))))
        except (TypeError, ValueError):
            opacity = 1.0
        resolved["background"] = {"path": background["path"], "opacity": opacity}
    return resolved


def new_skin_id(name: str, existing) -> str:
    """A file-name-safe id from the skin name that clashes with nothing."""
    base = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or "skin"
    candidate, index = base, 2
    while candidate in existing:
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def save_user_skin(config_dir, skin_id: str, skin: dict) -> Path:
    """Atomically write ``<config_dir>/skins/<skin_id>.json``."""
    if not SKIN_ID.match(skin_id):
        raise ValueError(f"Invalid skin id {skin_id!r}")
    directory = skins_dir(config_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{skin_id}.json"
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=f".{skin_id}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(without_private_keys(skin), handle, indent=4, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    return path


def delete_user_skin(config_dir, skin_id: str) -> None:
    if not SKIN_ID.match(skin_id):
        raise ValueError(f"Invalid skin id {skin_id!r}")
    path = skins_dir(config_dir) / f"{skin_id}.json"
    if path.exists():
        path.unlink()


def delete_unused_picture(config_dir, image: str) -> bool:
    """Delete a background PNG of the skins folder unless a user skin uses it."""
    if not isinstance(image, str) or not IMAGE_NAME.match(image):
        return False
    for skin in user_skins(config_dir).values():
        background = skin.get("background")
        if isinstance(background, dict) and background.get("image") == image:
            return False
    path = skins_dir(config_dir) / image
    if not path.is_file():
        return False
    path.unlink()
    return True
