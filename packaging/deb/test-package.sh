#!/usr/bin/env bash

# Builds the .deb from a local clone, installs it with apt, checks it and
# removes it again. Runs as root in a clean Debian or Ubuntu container (CI
# does this on every push):
#
#   docker run --rm -v "$PWD:/src:ro" debian:trixie bash /src/packaging/deb/test-package.sh /src
#
# The package is built from the commit checked out in the clone (HEAD).

set -euo pipefail

SRC=$(realpath "${1:?usage: test-package.sh <clone of asus-dialpad-driver>}")
APP=/usr/share/asus-dialpad-driver

echo "== prepare $(. /etc/os-release && echo "$PRETTY_NAME")"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates git build-essential dpkg-dev debhelper \
    dh-python python3 sudo > /tmp/prepare.log 2>&1 || { tail -40 /tmp/prepare.log; exit 1; }
git config --global --add safe.directory '*'

echo "== build"
OUT=$(mktemp -d)
bash "$SRC/packaging/deb/build.sh" -o "$OUT" > /tmp/build.log 2>&1 || { tail -40 /tmp/build.log; echo "build failed"; exit 1; }
PACKAGE=$(ls "$OUT"/asus-dialpad-driver_*_all.deb)
dpkg-deb --info "$PACKAGE" | sed -n '/Package:/,$p'
if dpkg-deb --contents "$PACKAGE" | grep -q '\.pyc$'; then
    echo "bytecode in the package (py3compile writes it at installation)"; exit 1
fi

echo "== install (apt resolves the dependencies; recommended packages left out)"
apt-get install -y -qq --no-install-recommends "$PACKAGE" > /tmp/install.log 2>&1 || { tail -40 /tmp/install.log; exit 1; }
grep -A2 'Finish the setup' /tmp/install.log

echo "== files"
bash "$SRC/packaging/check-files.sh"
test -e /usr/share/doc/asus-dialpad-driver/copyright

echo "== the libraries the driver imports"
find "$APP" -name '*.pyc' | sort > /tmp/pyc-installed
test -s /tmp/pyc-installed || { echo "no bytecode compiled at installation"; exit 1; }
(cd /tmp && python3 -I "$SRC/packaging/check-imports.py" "$APP")
echo "== the overlays and manager, with the recommended Qt, cairo and GTK packages"
apt-get install -y -qq --no-install-recommends python3-cairo python3-gi-cairo python3-pyside6.qtwidgets \
    qt6-svg-plugins gir1.2-gtk-4.0 gir1.2-gtk4layershell-1.0 gir1.2-rsvg-2.0 \
    > /tmp/recommends.log 2>&1 || { tail -40 /tmp/recommends.log; exit 1; }
(cd /tmp && python3 -I "$SRC/packaging/check-imports.py" "$APP" --manager --overlay)

echo "== asus-dialpad-setup"
bash "$SRC/packaging/check-setup.sh" tester

echo "== remove"
apt-get remove -y -qq asus-dialpad-driver >/dev/null
test ! -e "$APP/dialpad.py" && test ! -e /usr/bin/asus-dialpad-setup && test ! -e /usr/lib/udev/rules.d/70-asus-dialpad-driver.rules
apt-get purge -y -qq asus-dialpad-driver >/dev/null
if dpkg -S asus-dialpad-driver 2>/dev/null; then echo "files of the package left"; exit 1; fi
echo "== package test passed"
