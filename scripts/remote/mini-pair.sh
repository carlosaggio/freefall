#!/bin/sh
# Hermes-to-Freefall link, Mac mini side. Makes the bearer token, keeps it in the mini's login Keychain
# (service freefall-remote-mcp, account macbook) and sends it to the MacBook through SSH into a 0600
# file, which the MacBook's launch agent moves into its own Keychain. Never printed, never in argv.
#   sh mini-pair.sh [ssh target]     default: carlosaggio@carloss-macbook-pro
set -eu
T="${1:-carlosaggio@carloss-macbook-pro}"
KEY="${FREEFALL_MBP_KEY:-$HOME/.ssh/id_ed25519_mbp_migration}"
if ! security find-generic-password -s freefall-remote-mcp -a macbook >/dev/null 2>&1; then
  /usr/bin/python3 -I -c 'import secrets;print("add-generic-password -U -s freefall-remote-mcp -a macbook -w " + secrets.token_urlsafe(32))' \
    | security -i >/dev/null
fi
security find-generic-password -s freefall-remote-mcp -a macbook -w \
  | ssh -o IdentitiesOnly=yes -o BatchMode=yes -i "$KEY" "$T" 'mkdir -p ~/.freefall && chmod 700 ~/.freefall && umask 077 && cat > ~/.freefall/remote-mcp.token.import'
echo "token kept in the mini's Keychain (freefall-remote-mcp / macbook) and sent to the MacBook"
