#!/bin/sh
# MacBook-to-mini link, Mac mini side (fork carlos/skydive-grade). The mini's Freefall takes jobs from the
# MacBook's ff-mini client over Tailscale: Freefall's own MCP server on the mini's tailnet address only
# (100.75.127.16:8781), peer allow-list = the MacBook only (100.117.123.119), exact Host check, 43-character
# bearer token. The token lives in the mini's login Keychain (service freefall-remote-mcp, account freefall)
# and a copy goes through SSH into a 0600 file on the MacBook, which ff-mini moves into the MacBook's own
# Keychain (service freefall-mini-link, account mini) on first use. Never printed, never in argv.
#   sh mini-link.sh            make the token if missing, send it to the MacBook, install the launch agent (not started)
#   sh mini-link.sh --start    also start the link
#   sh mini-link.sh --off      stop and remove the launch agent (tokens stay in both Keychains)
# Rollback: sh mini-link.sh --off; security delete-generic-password -s freefall-remote-mcp -a freefall (mini),
#           security delete-generic-password -s freefall-mini-link -a mini (MacBook).
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
T="${FREEFALL_MBP:-carlosaggio@carloss-macbook-pro}"
KEY="${FREEFALL_MBP_KEY:-$HOME/.ssh/id_ed25519_mbp_migration}"
export FREEFALL_MCP_PEER="${FREEFALL_MCP_PEER:-100.117.123.119}" FREEFALL_PORT="${FREEFALL_PORT:-8766}"
if [ "${1:-}" = "--off" ]; then exec sh "$HERE/macbook-setup.sh" --off; fi
if ! security find-generic-password -s freefall-remote-mcp -a freefall >/dev/null 2>&1; then
  /usr/bin/python3 -I -c 'import secrets;print("add-generic-password -U -s freefall-remote-mcp -a freefall -w " + secrets.token_urlsafe(32))' \
    | security -i >/dev/null
fi
security find-generic-password -s freefall-remote-mcp -a freefall -w \
  | ssh -o IdentitiesOnly=yes -o BatchMode=yes -i "$KEY" "$T" 'mkdir -p ~/.freefall && chmod 700 ~/.freefall && umask 077 && cat > ~/.freefall/mini-link.token.import'
echo "token kept in the mini's Keychain (freefall-remote-mcp / freefall), copy sent to the MacBook for ff-mini"
exec sh "$HERE/macbook-setup.sh" --port "${FREEFALL_MCP_LINK_PORT:-8781}" ${1:+"$1"}
