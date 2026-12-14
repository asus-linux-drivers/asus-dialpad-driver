#!/usr/bin/env bash

# Builds the .rpm (Fedora) from this clone:
#
#   bash packaging/rpm/build.sh                # the checked-out commit (HEAD)
#   bash packaging/rpm/build.sh <commit>       # another commit, tag or branch
#   bash packaging/rpm/build.sh -o <dir> ...   # where the .rpm goes
#
# then: sudo dnf install ./asus-dialpad-driver-*.noarch.rpm and, once as your
# user, asus-dialpad-setup.
# Needs: sudo dnf install rpm-build python3-devel systemd-rpm-macros desktop-file-utils git
#
# rpmbuild runs in a temporary directory on a tarball made with git archive;
# the clone is never written to.

set -euo pipefail

SRC=$(realpath "$(dirname "$0")/../..")
OUT="${XDG_CACHE_HOME:-$HOME/.cache}/asus-dialpad-driver/rpm"
REV=HEAD
while (( $# )); do
    case $1 in
        -o) OUT=$2; shift 2 ;;
        -h|--help) sed -n '3,15p' "$0"; exit 0 ;;
        *) REV=$1; shift ;;
    esac
done

for tool in rpmbuild git; do
    command -v "$tool" >/dev/null || { echo "$tool is missing: sudo dnf install rpm-build python3-devel systemd-rpm-macros desktop-file-utils git"; exit 1; }
done

VERSION=$(bash "$SRC/packaging/version.sh" "$SRC" "$REV")
BUILD=$(mktemp -d)
trap 'rm -rf "$BUILD"' EXIT
mkdir -p "$BUILD/SOURCES"
git -C "$SRC" archive --format=tar.gz --prefix="asus-dialpad-driver-$VERSION/" \
    -o "$BUILD/SOURCES/asus-dialpad-driver-$VERSION.tar.gz" "$REV"
# The spec of the same commit.
git -C "$SRC" show "$REV:packaging/rpm/asus-dialpad-driver.spec" > "$BUILD/asus-dialpad-driver.spec"

rpmbuild -bb --define "_topdir $BUILD" --define "dialpad_version $VERSION" "$BUILD/asus-dialpad-driver.spec"

mkdir -p "$OUT"
cp "$BUILD"/RPMS/noarch/asus-dialpad-driver-"$VERSION"-*.noarch.rpm "$OUT/"
RPM=$(cd "$OUT" && ls -t asus-dialpad-driver-"$VERSION"-*.noarch.rpm | head -1)
echo
echo "Built $OUT/$RPM"
echo "Install: sudo dnf install $OUT/$RPM"
