#!/usr/bin/env bash

# Prints the package version of a commit, like the Arch package's pkgver:
# the latest release in CHANGELOG.md, the number of commits and the hash
# (2.6.0.r512.g1a2b3c4).
#
#   bash packaging/version.sh <clone> [<commit>]

set -euo pipefail

SRC=${1:?usage: version.sh <clone> [<commit>]}
REV=$(git -C "$SRC" rev-parse "${2:-HEAD}^{commit}")
RELEASE=$(git -C "$SRC" show "$REV:CHANGELOG.md" | sed -n 's/^## \([0-9][0-9.]*\) .*/\1/p' | head -1)
printf "%s.r%s.g%s\n" "${RELEASE:-0}" "$(git -C "$SRC" rev-list --count "$REV")" "$(git -C "$SRC" rev-parse --short=7 "$REV")"
