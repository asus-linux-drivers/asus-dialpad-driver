#!/usr/bin/env bash

# Runs asus-dialpad-setup of an installed package as root and as a test user,
# in the package tests (packaging/*/test-package.sh). A container has no user
# service manager, so enabling the services only warns.

set -euo pipefail

TESTER=${1:?usage: check-setup.sh <user to create>}

if /usr/bin/asus-dialpad-setup >/dev/null 2>&1; then echo "setup ran as root"; exit 1; fi
id "$TESTER" >/dev/null 2>&1 || useradd -m "$TESTER"
echo "$TESTER ALL=(ALL) NOPASSWD: ALL" > "/etc/sudoers.d/$TESTER"
as_tester() {
    sudo -u "$TESTER" -H env XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=niri "$@"
}

as_tester asus-dialpad-setup > /tmp/setup.log 2>&1 || { cat /tmp/setup.log; echo "setup failed"; exit 1; }
cat /tmp/setup.log
for group in input i2c uinput; do
    id -nG "$TESTER" | tr ' ' '\n' | grep -qx "$group" || { echo "$TESTER not in $group"; exit 1; }
done
test "$(as_tester asus-dialpad-layout config-get socket_enabled)" = 1
as_tester asus-dialpad-setup --no-overlay > /tmp/setup.log 2>&1 || { cat /tmp/setup.log; exit 1; }
test "$(as_tester asus-dialpad-layout config-get socket_enabled)" = 0

# The layouts and the layout the driver's service would start with.
as_tester asus-dialpad-layout list | grep -qx proartp16
LAYOUT=$(as_tester python3 -c '
import os, runpy, sys
os.execv = lambda path, argv: print(argv[2], argv[3])
sys.argv = ["asus-dialpad-driver"]
runpy.run_path("/usr/bin/asus-dialpad-driver", run_name="__main__")')
echo "driver service would start: $LAYOUT"
case "$LAYOUT" in
    asusvivobook16x\ /home/$TESTER/.config/asus-dialpad-driver/|proartp16\ /home/$TESTER/.config/asus-dialpad-driver/|zenbookpro14\ /home/$TESTER/.config/asus-dialpad-driver/) ;;
    *) echo "unexpected driver arguments"; exit 1 ;;
esac
echo "setup ok"
