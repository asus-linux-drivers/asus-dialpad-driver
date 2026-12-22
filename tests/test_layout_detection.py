
"""Test detection of the DialPad layout without starting the driver or opening devices.

Run: python -m unittest discover -s tests -p 'test_layout_detection.py' -v
"""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import layout_detection
from layout_detection import detect_layout, read_touchpad_ids

UNKNOWN = (None, None)


class DetectLayoutTests(unittest.TestCase):
    def detect(self, product_name, touchpad_ids=UNKNOWN):
        return detect_layout(str(ROOT), product_name, touchpad_ids)

    def test_by_laptop_model(self):
        self.assertEqual(
            self.detect("ProArt P16 H7606WX_H7606WX"),
            "proartp16",
        )

    def test_by_full_laptop_name(self):
        self.assertEqual(
            self.detect("ProArt PX13 HN7306EAC"),
            "proartp16",
        )

    def test_by_touchpad(self):
        self.assertEqual(
            self.detect("Unknown laptop", ("2808", "0357")),
            "proartp16",
        )
        self.assertEqual(
            self.detect("", ("2808", "0357")),
            "proartp16",
        )

    def test_full_laptop_name_has_priority_over_touchpad_ids(self):
        self.assertEqual(
            self.detect(
                "Vivobook_ASUSLaptop M7600QE_M7600QE",
                ("2808", "0357"),
            ),
            "asusvivobook16x",
        )

    def test_unknown_laptop_and_touchpad(self):
        self.assertIsNone(self.detect("Unknown laptop", ("FFFF", "FFFF")))
        self.assertIsNone(self.detect("", UNKNOWN))

    def test_event_count_is_compared_as_number(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "layouts").mkdir()
            for layout in ("proartp16", "asusvivobook16x"):
                (base / "layouts" / f"{layout}.py").touch()

            (base / layout_detection.LAPTOP_TABLE).touch()
            (base / layout_detection.TOUCHPAD_TABLE).write_text(
                "Vendor ID,Product ID,ACPI ID,Base layout,Laptop,Event count\n"
                "093A,3014,ASCP1A01:00,proartp16,ProArt P16 H7606WX_H7606WX,9\n"
                "093A,3014,ASCP1A01:00,asusvivobook16x,ProArt P16 H7606WX_H7606WX,15\n"
                "093A,3014,ASCP1A01:00,,ProArt P16 H7606WX_H7606WX,99\n",
                encoding="utf-8",
            )

            self.assertEqual(
                detect_layout(
                    str(base),
                    "ProArt P16 H7606WX_H7606WX",
                    UNKNOWN,
                ),
                "asusvivobook16x",
            )


class ReadTouchpadIdsTests(unittest.TestCase):
    def read(self, *names):
        with tempfile.NamedTemporaryFile("w") as f:
            f.write("".join(f'N: Name="{name}"\n' for name in names))
            f.flush()
            with patch.object(layout_detection, "sleep"):
                return read_touchpad_ids(f.name)

    def test_supported_touchpad_prefixes(self):
        for prefix in ("ASUE", "ELAN", "ASUP", "ASUF", "ASCP", "ASCF", "ASCE"):
            with self.subTest(prefix=prefix):
                self.assertEqual(
                    self.read(f"{prefix}1410:00 04F3:3230 Touchpad"),
                    ("04F3", "3230"),
                )

    def test_touchscreen_is_skipped(self):
        self.assertEqual(
            self.read(
                "ELAN9009:00 04F3:2C23 Touchpad",
                "ASCE9008:00 04F3:9008 Touchpad",
            ),
            UNKNOWN,
        )

    def test_no_touchpad(self):
        self.assertEqual(
            self.read("AT Translated Set 2 keyboard"),
            UNKNOWN,
        )


if __name__ == "__main__":
    unittest.main()
