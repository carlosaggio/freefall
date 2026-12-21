#!/bin/sh
# Build Freefall.dmg from a committed ref of this fork, in a throwaway folder.
# Same recipe as ~/dev/freefall-audit/tools/build-our-own.sh (21 Dec 2026),
# for our branch instead of an upstream tag. Nothing is installed, no
# permission is granted, no server is started, no signing identity is used
# (ad-hoc signature, not notarized, no keychain change).
#
#   scripts/build_ours.sh [ref]          default: HEAD
#
# Needs Command Line Tools with Swift 6, python3 >= 3.11, network to
# github.com and pypi.org (hash-pinned downloads), and must run outside
# Claude Code's sandbox (SwiftPM's sandbox-exec cannot nest).
set -eu
REF="${1:-HEAD}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"
COMMIT="$(git -C "$SRC" rev-parse "$REF^{commit}")"
OUT="${TMPDIR:-/tmp}/freefall-build-ours-$(echo "$COMMIT" | cut -c1-12)"
rm -rf "$OUT"; mkdir -p "$OUT"
git -C "$SRC" archive "$COMMIT" | tar -x -C "$OUT"
cd "$OUT"
FREEFALL_DMG_WORK="$OUT/build/dmg" sh scripts/build_dmg.sh
echo "commit: $COMMIT"
shasum -a 256 dist/Freefall.dmg
codesign -dv --verbose=2 build/dmg/stage/Freefall.app 2>&1 | grep -E 'Identifier|Signature|flags'
echo "artifact: $OUT/dist/Freefall.dmg"
