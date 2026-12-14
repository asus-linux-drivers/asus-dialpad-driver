#!/usr/bin/env bash

# Builds the .rpm from a local clone, installs it with dnf, checks it and
# removes it again. Runs as root in a clean Fedora container (CI does this
# on every push):
#
#   docker run --rm -v "$PWD:/src:ro" fedora:latest bash /src/packaging/rpm/test-package.sh /src
#
# The package is built from the commit checked out in the clone (HEAD).

set -euo pipefail

SRC=$(realpath "${1:?usage: test-package.sh <clone of asus-dialpad-driver>}")
APP=/usr/share/asus-dialpad-driver

echo "== prepare $(. /etc/os-release && echo "$PRETTY_NAME")"
dnf -y install git rpm-build python3-devel systemd-rpm-macros desktop-file-utils sudo \
    > /tmp/prepare.log 2>&1 || { tail -40 /tmp/prepare.log; exit 1; }
git config --global --add safe.directory '*'

echo "== build"
OUT=$(mktemp -d)
bash "$SRC/packaging/rpm/build.sh" -o "$OUT" > /tmp/build.log 2>&1 || { tail -40 /tmp/build.log; echo "build failed"; exit 1; }
PACKAGE=$(ls "$OUT"/asus-dialpad-driver-*.noarch.rpm)
rpm -qip "$PACKAGE" | grep -E '^(Name|Version|Release)'
rpm -qp --requires "$PACKAGE" | grep -v '^rpmlib(' | tr '\n' ' '; echo

echo "== install (dnf resolves the dependencies; weak dependencies left out)"
dnf -y install --setopt=install_weak_deps=False "$PACKAGE" > /tmp/install.log 2>&1 || { tail -40 /tmp/install.log; exit 1; }
grep -A1 'Finish the setup' /tmp/install.log

echo "== files"
bash "$SRC/packaging/check-files.sh"
test -e /usr/share/licenses/asus-dialpad-driver/LICENSE.md

echo "== the libraries the driver imports"
find "$APP" -name '*.pyc' | sort > /tmp/pyc-installed
test -s /tmp/pyc-installed || { echo "no bytecode in the package"; exit 1; }
(cd /tmp && python3 -I "$SRC/packaging/check-imports.py" "$APP")
find "$APP" -name '*.pyc' | sort | diff /tmp/pyc-installed - || { echo "bytecode missing from the package"; exit 1; }
echo "== the overlays and manager, with only the recommended Qt, cairo and GTK packages"
dnf -y install --setopt=install_weak_deps=False python3-cairo python3-pyside6 qt6-qtsvg gtk4-layer-shell \
    gobject-introspection librsvg2 > /tmp/recommends.log 2>&1 || { tail -40 /tmp/recommends.log; exit 1; }
(cd /tmp && python3 -I "$SRC/packaging/check-imports.py" "$APP" --manager --overlay)

echo "== asus-dialpad-setup"
bash "$SRC/packaging/check-setup.sh" tester

echo "== remove"
dnf -y remove asus-dialpad-driver > /tmp/remove.log 2>&1 || { tail -40 /tmp/remove.log; exit 1; }
test ! -e "$APP/dialpad.py" && test ! -e /usr/bin/asus-dialpad-setup && test ! -e /usr/lib/udev/rules.d/70-asus-dialpad-driver.rules
if rpm -q asus-dialpad-driver >/dev/null; then echo "still installed"; exit 1; fi
echo "== package test passed"
