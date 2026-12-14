"""Imports what the installed driver, overlay and manager need, with the
system's Python, as the package tests (packaging/*/test-package.sh) run it:

    python3 -I packaging/check-imports.py /usr/share/asus-dialpad-driver [--manager] [--overlay]

The driver's own top-level imports are read from dialpad.py (importing it
would open devices), so a new library there is checked without changing this
file; imports inside try blocks are optional and skipped.
"""

import ast
from pathlib import Path
import sys
import tempfile

app = sys.argv[1]
sys.path.insert(0, app)

tree = ast.parse(Path(app, "dialpad.py").read_text(encoding="utf-8"))
for node in tree.body:
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        exec(ast.unparse(node), {})
print("driver imports ok")

import dialpad_desktop, dialpad_gesture, dialpad_passthrough, dialpad_runtime  # noqa: E402,E401,F401
import dialpad_capture, dialpad_icons, dialpad_presets, dialpad_skins  # noqa: E402,E401,F401
from dialpad_layout import discover_layouts, load_path  # noqa: E402
import dialpad_layout_linux  # noqa: E402

layouts = discover_layouts(tempfile.mkdtemp(), app)
assert {source.identifier for source in layouts} >= {"asusvivobook16x", "proartp16", "zenbookpro14"}, layouts
for source in layouts:
    # Compiling resolves every event name with the system's python-libevdev.
    dialpad_layout_linux.compile_layout(load_path(source.path))
assert dialpad_skins.load_skins(), "built-in skins not found"
assert dialpad_layout_linux.suggest_layout("ProArt P16 H7606WV_H7606WV", "", "",
                                           Path(app, "laptop_touchpad_dialpad_layouts.csv").read_text()) == "proartp16"
print("driver modules ok")

if "--manager" in sys.argv:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import dialpad_layout_manager  # noqa: F401
    import dialpad_ui  # noqa: F401
    print("manager and overlay imports ok")

if "--overlay" in sys.argv:
    # Without one of these the layer-shell overlay is unsupported and the Qt
    # overlay, which can take the keyboard focus, is used instead.
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gtk4LayerShell", "1.0")
    gi.require_version("Rsvg", "2.0")
    gi.require_foreign("cairo")
    from gi.repository import Gtk, Gtk4LayerShell, Rsvg  # noqa: F401
    print("layer-shell overlay imports ok")
