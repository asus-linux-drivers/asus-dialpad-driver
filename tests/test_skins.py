import json
from pathlib import Path
import tempfile
import unittest

from dialpad_skins import (
    DEFAULT_SKIN, FALLBACK_SKIN, delete_unused_picture, drag_outline, load_skins, new_skin_id, parse_color,
    resolve_skin, save_user_skin, skin_from_payload, skin_payload, skins_dir, delete_user_skin,
)


class SkinTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name)

    def test_user_skin_inherits_from_its_base_and_overrides_a_builtin(self):
        save_user_skin(self.config, "bronze-square", {
            "name": "Bronze square", "base": "proart", "shape": "square", "tileSize": 9,
            "palette": {"text": "#ff000080", "shadow": "dark", "rim": [2, -1, 0.5]},
        })
        save_user_skin(self.config, "glass", {"menu": "segments"})
        skins = load_skins(self.config)
        proart = resolve_skin(skins, "proart")
        skin = resolve_skin(skins, "bronze-square")
        self.assertEqual(skin["shape"], "square")
        self.assertEqual(skin["tileSize"], 1.25, "clamped to the largest tile")
        self.assertEqual(skin["palette"]["text"], (1.0, 0.0, 0.0, 128 / 255))
        self.assertEqual(skin["palette"]["rim"], (1.0, 0.0, 0.5, 1.0), "channels are clamped")
        self.assertEqual(skin["palette"]["shadow"], proart["palette"]["shadow"], "a broken value keeps the base")
        self.assertEqual(skin["palette"]["surfaceTop"], proart["palette"]["surfaceTop"])
        self.assertEqual(resolve_skin(skins, "glass")["menu"], "segments", "a user file wins on the same id")
        self.assertEqual(resolve_skin(load_skins(), "glass")["menu"], "bubbles")

    def test_unknown_cyclic_and_broken_skins_still_paint(self):
        skins = {"a": {"base": "b", "menu": "segments"}, "b": {"base": "a"}}
        self.assertEqual(resolve_skin(skins, "a")["menu"], "segments")
        default = resolve_skin(load_skins(), "no-such-skin")
        self.assertEqual(default, resolve_skin(load_skins(), DEFAULT_SKIN))
        custom = resolve_skin({"x": {"shape": "custom", "outline": {"points": [1, 2]}}}, "x")
        self.assertEqual(custom["shape"], "circle", "an invalid outline falls back to a circle")
        self.assertEqual(parse_color("not a colour", (0, 0, 0, 1)), (0, 0, 0, 1))
        self.assertEqual(len(FALLBACK_SKIN["palette"]), 16)

    def test_background_pictures_live_next_to_the_skin_file(self):
        save_user_skin(self.config, "photo", {"background": {"image": "wood.png", "opacity": 3}})
        save_user_skin(self.config, "escape", {"background": {"image": "../secret.png"}})
        skins = load_skins(self.config)
        self.assertEqual(resolve_skin(skins, "photo")["background"],
                         {"path": str(skins_dir(self.config) / "wood.png"), "opacity": 1.0})
        self.assertIsNone(resolve_skin(skins, "escape")["background"])

    def test_the_overlay_receives_the_resolved_skin_unchanged(self):
        save_user_skin(self.config, "photo", {"base": "classic", "accent": "#336699",
                                              "outline": {"points": [1, 1.4, 1, 1.4], "smooth": False},
                                              "shape": "custom", "background": {"image": "wood.png"}})
        skin = resolve_skin(load_skins(self.config), "photo")
        received = skin_from_payload(json.loads(json.dumps(skin_payload(skin))))
        self.assertEqual(received, skin)
        self.assertEqual(skin_from_payload(None), resolve_skin(load_skins(), DEFAULT_SKIN))

    def test_saving_validates_ids_and_new_ids_never_clash(self):
        with self.assertRaises(ValueError):
            save_user_skin(self.config, "../escape", {})
        path = save_user_skin(self.config, "mine", {"name": "Mine", "__dir": "/not/saved"})
        self.assertEqual(json.loads(path.read_text()), {"name": "Mine"})
        self.assertEqual(new_skin_id("Mine!", {"mine"}), "mine-2")
        delete_user_skin(self.config, "mine")
        self.assertFalse(path.exists())
        self.assertEqual(list(skins_dir(self.config).iterdir()), [], "no temporary file is left behind")

    def test_dragging_an_outline_point_snaps_limits_and_mirrors(self):
        square = [1.0, 1.41] * 4
        self.assertEqual(drag_outline(square, 1, 0.83), [1.0, 0.85, 1.0, 1.41, 1.0, 1.41, 1.0, 0.85])
        self.assertEqual(drag_outline(square, 1, 0.83, mirror=False)[7], 1.41)
        self.assertEqual(drag_outline(square, 0, 0.1)[0], 0.5, "never closer than the minimum radius")
        self.assertEqual(drag_outline(square, 0, 3)[0], 1.08, "the top point stays inside the square")
        self.assertEqual(drag_outline(square, 1, 3)[1], 1.5, "a diagonal point reaches at most 1.5")

    def test_only_unused_imported_pictures_are_deleted(self):
        save_user_skin(self.config, "photo", {"background": {"image": "wood.png"}})
        for name in ("wood.png", "spare.png"):
            (skins_dir(self.config) / name).write_bytes(b"png")
        self.assertFalse(delete_unused_picture(self.config, "wood.png"))
        self.assertFalse(delete_unused_picture(self.config, "../photo.json"))
        self.assertTrue(delete_unused_picture(self.config, "spare.png"))
        self.assertEqual(sorted(path.name for path in skins_dir(self.config).iterdir()), ["photo.json", "wood.png"])


if __name__ == "__main__":
    unittest.main()
