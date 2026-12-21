#!/bin/sh
# Build Freefall.dmg from a committed ref of this fork, in a throwaway folder.
# Same recipe as ~/dev/freefall-audit/tools/build-our-own.sh (21 Dec 2026),
# for our branch instead of an upstream tag. Nothing is installed, no
# permission is granted, no server is started, no signing identity is used
# (ad-hoc signature, not notarized, no keychain change).
#
#   scripts/build_ours.sh [ref]          default: HEAD
#   FREEFALL_OURS_SIGNING=stable scripts/build_ours.sh [ref]
#       sign with the one self-signed identity "Freefall Local Signing" (app/scripts/local-identity.sh: its
#       own keychain ~/Library/Keychains/freefall-signing.keychain-db, created on first use, password in a
#       0600 file in ~/Library/Application Support/Freefall). Every build then has the same designated
#       requirement (identifier + certificate), so macOS keeps Screen Recording, Accessibility and
#       Microphone across reinstalls, on any Mac it is copied to (scp/rsync: no quarantine). The first
#       stable install needs the grants once more (the requirement changes from ad hoc).
#       Rollback: build without it; security delete-keychain ~/Library/Keychains/freefall-signing.keychain-db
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
if [ "${FREEFALL_OURS_SIGNING:-adhoc}" = stable ]; then
  OLD_KCS="$(security list-keychains -d user | tr -d '"' | xargs)"
  restore() { # shellcheck disable=SC2086
    security list-keychains -d user -s $OLD_KCS; }
  trap restore EXIT
  FREEFALL_SIGN_ID="$(sh app/scripts/local-identity.sh)"
  # shellcheck disable=SC2086
  security list-keychains -d user -s $OLD_KCS "$HOME/Library/Keychains/freefall-signing.keychain-db"
  export FREEFALL_SIGN_ID FREEFALL_SIGN_LOCAL=1
fi
FREEFALL_DMG_WORK="$OUT/build/dmg" sh scripts/build_dmg.sh
echo "commit: $COMMIT"
shasum -a 256 dist/Freefall.dmg
codesign -dv --verbose=2 build/dmg/stage/Freefall.app 2>&1 | grep -E 'Identifier|Signature|flags|Authority'
codesign -d -r- build/dmg/stage/Freefall.app 2>&1 | grep designated
echo "artifact: $OUT/dist/Freefall.dmg"
