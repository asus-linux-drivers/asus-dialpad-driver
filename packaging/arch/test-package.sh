#!/usr/bin/env bash

# Builds the Arch package from a local clone, installs it, checks it and
# removes it again. Runs as root in a clean archlinux container (CI does this
# on every push):
#
#   docker run --rm -v "$PWD:/src:ro" archlinux:latest bash /src/packaging/arch/test-package.sh /src
#
# The package is built from the commit checked out in the clone (HEAD).

set -euo pipefail

SRC=$(realpath "${1:?usage: test-package.sh <clone of asus-dialpad-driver>}")
APP=/usr/share/asus-dialpad-driver
TESTER=tester

pacman -Syu --noconfirm --needed base-devel git sudo >/dev/null
git config --global --add safe.directory '*'

# makepkg refuses to run as root.
id builder >/dev/null 2>&1 || useradd -m builder
echo "builder ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/builder
sudo -u builder git config --global --add safe.directory '*'
BUILD=$(mktemp -d)
cp "$SRC"/packaging/arch/{PKGBUILD,asus-dialpad-driver.install} "$BUILD/"
chown -R builder "$BUILD"
COMMIT=$(git -C "$SRC" rev-parse HEAD)

echo "== build (makepkg -s installs the dependencies)"
(cd "$BUILD" && sudo -u builder env ASUS_DIALPAD_DRIVER_SOURCE="file://$SRC#commit=$COMMIT" makepkg -s --noconfirm)
PACKAGE=$(ls "$BUILD"/asus-dialpad-driver-git-*.pkg.tar.zst)

echo "== install"
pacman -U --noconfirm "$PACKAGE"
# The optional parts the layout manager and overlays use.
pacman -S --noconfirm --needed python-cairo pyside6 qt6-svg gtk4-layer-shell librsvg >/dev/null

echo "== files"
bash "$SRC/packaging/check-files.sh"
test -e /usr/share/licenses/asus-dialpad-driver-git/LICENSE.md
if find "$APP" -newer "$PACKAGE" -name '*.pyc' | grep -q .; then
    echo "bytecode written after installing (not compiled in the package)"; exit 1
fi

echo "== the libraries the driver, overlay and manager import"
(cd /tmp && python3 -I "$SRC/packaging/check-imports.py" "$APP" --manager --overlay)

echo "== asus-dialpad-setup"
bash "$SRC/packaging/check-setup.sh" "$TESTER"

echo "== remove"
pacman -R --noconfirm asus-dialpad-driver-git
test ! -e "$APP" && test ! -e /usr/bin/asus-dialpad-setup && test ! -e /usr/lib/udev/rules.d/70-asus-dialpad-driver.rules
echo "== package test passed"
