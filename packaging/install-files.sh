#!/usr/bin/env bash

# Puts the driver's files where distribution packages install them, below a
# package root. One list for every package: the PKGBUILD (packaging/arch),
# debian/rules (packaging/deb) and the RPM spec (packaging/rpm) call it from
# the root of the source tree:
#
#   bash packaging/install-files.sh <package root> [--no-bytecode]
#
# --no-bytecode leaves compiling to the package's own tools (Debian compiles
# at installation with py3compile, the RPM spec with %py_byte_compile).
#
# Like the Nix package, the programs live in /usr/share/asus-dialpad-driver
# and each user's configuration in ${XDG_CONFIG_HOME:-~/.config}/asus-dialpad-driver;
# the user services keep the installer's names (asus_dialpad_driver@<user>.service).

set -euo pipefail

ROOT=${1:?usage: install-files.sh <package root> [--no-bytecode]}
BYTECODE=1
[[ ${2:-} == --no-bytecode ]] && BYTECODE=0

SLUG=asus-dialpad-driver
DATA_DIR=/usr/share/$SLUG
APP=$ROOT$DATA_DIR
PYTHON_BIN=/usr/bin/python3

# The driver, the floating overlay, the layout manager and their data.
install -Dm644 -t "$APP" dialpad.py dialpad_*.py dialpad_events.json dialpad_skins.json \
    bundled-layouts.json laptop_dialpad_layouts laptop_touchpad_dialpad_layouts.csv
shopt -s nullglob
install -Dm644 -t "$APP/layouts" layouts/*.py layouts/*.json
shopt -u nullglob
install -Dm644 -t "$APP/locales" locales/en_US.json locales/zh_CN.json locales/zh_TW.json
if (( BYTECODE )); then
    "${PYTHON:-python3}" -m compileall -q -d "$DATA_DIR" "$APP"
fi

# Commands: the same configuration directory as the Nix package's wrappers.
install -dm755 "$ROOT/usr/bin"
config_dir='os.environ.get("DIALPAD_CONFIG_DIR") or str(Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "asus-dialpad-driver")'
for tool in asus-dialpad-layout:dialpad_layout.py asus-dialpad-layout-manager:dialpad_layout_manager.py; do
    cat > "$ROOT/usr/bin/${tool%%:*}" <<EOF
#!$PYTHON_BIN
import os
from pathlib import Path
import runpy
import sys
root = "$DATA_DIR"
sys.path.insert(0, root)
config = $config_dir
sys.argv[1:1] = ["--config-dir", config, "--install-dir", root]
runpy.run_path(root + "/${tool#*:}", run_name="__main__")
EOF
done
# The driver for the user service: a layout chosen in the configuration wins,
# otherwise the installer's offline suggestion for this laptop.
cat > "$ROOT/usr/bin/asus-dialpad-driver" <<EOF
#!$PYTHON_BIN
import os
from pathlib import Path
import sys
root = "$DATA_DIR"
sys.path.insert(0, root)
from dialpad_layout import discover_layouts
from dialpad_layout_linux import read_layout_suggestion
config = $config_dir
available = {source.identifier for source in discover_layouts(config, root)}
layout = sys.argv[1] if len(sys.argv) > 1 else read_layout_suggestion(root)
if layout not in available:
    layout = "asusvivobook16x"
os.execv(sys.executable, [sys.executable, root + "/dialpad.py", layout, config + "/"])
EOF
install -m755 packaging/asus-dialpad-setup "$ROOT/usr/bin/asus-dialpad-setup"
chmod 755 "$ROOT"/usr/bin/asus-dialpad-layout "$ROOT"/usr/bin/asus-dialpad-layout-manager "$ROOT/usr/bin/asus-dialpad-driver"

install -dm755 "$ROOT/usr/share/applications"
cat > "$ROOT/usr/share/applications/asus-dialpad-layout-manager.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=DialPad Layout Manager
Comment=Edit and activate Asus DialPad layouts
Exec=/usr/bin/asus-dialpad-layout-manager
Icon=input-gaming
Terminal=false
Categories=Settings;HardwareSettings;
EOF
chmod 644 "$ROOT/usr/share/applications/asus-dialpad-layout-manager.desktop"

# System integration: user services, device access, kernel modules, groups.
install -Dm644 -t "$ROOT/usr/lib/systemd/user" packaging/asus_dialpad_driver@.service \
    packaging/asus_dialpad_driver_ui@.service
install -Dm644 packaging/70-$SLUG.rules "$ROOT/usr/lib/udev/rules.d/70-$SLUG.rules"
install -Dm644 packaging/$SLUG.modules-load "$ROOT/usr/lib/modules-load.d/$SLUG.conf"
install -Dm644 packaging/$SLUG.sysusers "$ROOT/usr/lib/sysusers.d/$SLUG.conf"

install -Dm644 -t "$ROOT/usr/share/doc/$SLUG" README.md CHANGELOG.md
