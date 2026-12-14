#!/usr/bin/env bash

# Checks the files of an installed package (Arch, Debian or RPM), as root in
# the package tests (packaging/*/test-package.sh).

set -euo pipefail

APP=/usr/share/asus-dialpad-driver
for path in \
    "$APP/dialpad.py" "$APP/dialpad_ui.py" "$APP/dialpad_layout_manager.py" "$APP/dialpad_overlay_gtk.py" \
    "$APP/dialpad_skins.json" "$APP/dialpad_events.json" "$APP/bundled-layouts.json" \
    "$APP/laptop_touchpad_dialpad_layouts.csv" "$APP/layouts/proartp16.py" "$APP/locales/zh_CN.json" \
    /usr/bin/asus-dialpad-driver /usr/bin/asus-dialpad-layout /usr/bin/asus-dialpad-layout-manager \
    /usr/bin/asus-dialpad-setup /usr/share/applications/asus-dialpad-layout-manager.desktop \
    "/usr/lib/systemd/user/asus_dialpad_driver@.service" "/usr/lib/systemd/user/asus_dialpad_driver_ui@.service" \
    /usr/lib/udev/rules.d/70-asus-dialpad-driver.rules /usr/lib/modules-load.d/asus-dialpad-driver.conf \
    /usr/lib/sysusers.d/asus-dialpad-driver.conf; do
    test -e "$path" || { echo "missing: $path"; exit 1; }
done
for tool in asus-dialpad-driver asus-dialpad-layout asus-dialpad-layout-manager asus-dialpad-setup; do
    test -x "/usr/bin/$tool" || { echo "not executable: $tool"; exit 1; }
done
grep -qx "ExecStart=/usr/bin/asus-dialpad-driver" "/usr/lib/systemd/user/asus_dialpad_driver@.service"
grep -qx "ExecStart=/usr/bin/python3 $APP/dialpad_ui.py" "/usr/lib/systemd/user/asus_dialpad_driver_ui@.service"
for unit in asus_dialpad_driver@ asus_dialpad_driver_ui@; do
    grep -qx "NoNewPrivileges=yes" "/usr/lib/systemd/user/$unit.service" || { echo "$unit is not hardened"; exit 1; }
    # The user services are enabled per user by asus-dialpad-setup, never for every user.
    test ! -e "/etc/systemd/user/graphical-session.target.wants/$unit.service"
done
getent group i2c >/dev/null
getent group uinput >/dev/null
echo "files ok"
