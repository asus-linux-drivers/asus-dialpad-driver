#!/usr/bin/env bash

# Builds the .deb (Debian 13, Ubuntu 25.04 or newer) from this clone:
#
#   bash packaging/deb/build.sh                # the checked-out commit (HEAD)
#   bash packaging/deb/build.sh <commit>       # another commit, tag or branch
#   bash packaging/deb/build.sh -o <dir> ...   # where the .deb goes
#
# then: sudo apt install ./asus-dialpad-driver_*.deb and, once as your user,
# asus-dialpad-setup. Needs: sudo apt install build-essential debhelper dh-python git
#
# The package is built from a copy exported with git archive in a temporary
# directory; the clone is never written to.

set -euo pipefail

SRC=$(realpath "$(dirname "$0")/../..")
OUT="${XDG_CACHE_HOME:-$HOME/.cache}/asus-dialpad-driver/deb"
REV=HEAD
while (( $# )); do
    case $1 in
        -o) OUT=$2; shift 2 ;;
        -h|--help) sed -n '3,13p' "$0"; exit 0 ;;
        *) REV=$1; shift ;;
    esac
done

for tool in dpkg-buildpackage dh dh_python3 git; do
    command -v "$tool" >/dev/null || { echo "$tool is missing: sudo apt install build-essential debhelper dh-python git"; exit 1; }
done

VERSION=$(bash "$SRC/packaging/version.sh" "$SRC" "$REV")
BUILD=$(mktemp -d)
trap 'rm -rf "$BUILD"' EXIT
TREE="$BUILD/asus-dialpad-driver-$VERSION"
mkdir -p "$TREE"
git -C "$SRC" archive "$REV" | tar -x -C "$TREE"
cp -r "$TREE/packaging/deb/debian" "$TREE/debian"
cat > "$TREE/debian/changelog" <<EOF
asus-dialpad-driver ($VERSION) unstable; urgency=medium

  * Built from commit $(git -C "$SRC" rev-parse "$REV^{commit}").

 -- $(sed -n 's/^Maintainer: //p' "$TREE/debian/control")  $(git -C "$SRC" log -1 --format=%cD "$REV")
EOF

(cd "$TREE" && dpkg-buildpackage --build=binary --no-sign)

mkdir -p "$OUT"
cp "$BUILD/asus-dialpad-driver_${VERSION}_all.deb" "$OUT/"
echo
echo "Built $OUT/asus-dialpad-driver_${VERSION}_all.deb"
echo "Install: sudo apt install $OUT/asus-dialpad-driver_${VERSION}_all.deb"
