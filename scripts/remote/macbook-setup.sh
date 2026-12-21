#!/bin/sh
# Hermes-to-Freefall link, MacBook side (fork carlos/skydive-grade).
#   sh macbook-setup.sh            make the token (once) and install the launch agent, not started
#   sh macbook-setup.sh --start    also start it (needs a Freefall build with the Tailscale listen check)
#   sh macbook-setup.sh --off      stop and remove the launch agent (the token stays in the Keychain)
# --start also writes mcp_allowed_sources (the mini's Tailscale address, FREEFALL_MCP_PEER to change it) to the
# user config if it is missing: any other peer is refused before its token is looked at.
# The link is Freefall's own MCP server over streamable HTTP, listening only on this Mac's Tailscale
# address (Freefall refuses any other address), behind a 43-character bearer token. The mini makes the
# token (mini-pair.sh), keeps it in its Keychain and sends it here through SSH into a 0600 file, which
# the launch agent moves into this Mac's login Keychain on its first start. Never printed.
set -eu
SVC=freefall-remote-mcp
LABEL=com.carlos.freefall-remote-mcp
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
APP=/Applications/Freefall.app/Contents/Resources/brain/python/bin/python3
TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
[ -x "$TS" ] || TS="$(command -v tailscale || true)"
if [ "${1:-}" = "--off" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST" "$HOME/.freefall/remote-mcp.sh"
  echo "remote link off"; exit 0
fi
[ -x "$APP" ] || { echo "Freefall is not in /Applications"; exit 1; }
IP="$( { [ -n "$TS" ] && "$TS" ip -4 2>/dev/null; } | head -1)"
[ -n "$IP" ] || IP="$(ifconfig | awk '/inet 100\./ {print $2; exit}')"   # the tailnet interface, when no CLI is installed
case "$IP" in 100.*) ;; *) echo "no Tailscale address on this Mac"; exit 1;; esac
mkdir -p "$HOME/.freefall" && chmod 700 "$HOME/.freefall"
umask 077
cat > "$HOME/.freefall/remote-mcp.sh" <<SH
#!/bin/sh
# Runs in Carlos's login session, where the Keychain is open (an SSH session cannot write it).
# First start: a token the mini sent (mini-pair.sh, a 0600 file) moves into the Keychain and the file goes.
IMPORT="\$HOME/.freefall/remote-mcp.token.import"
if [ -s "\$IMPORT" ]; then
  awk 'NF==1 && length(\$0)>=32 {print "add-generic-password -U -s $SVC -a freefall -w " \$0}' "\$IMPORT" | security -i >/dev/null && rm -f "\$IMPORT"
fi
FREEFALL_MCP_TOKEN="\$(security find-generic-password -s $SVC -a freefall -w)" || exit 1
export FREEFALL_MCP_TOKEN FREEFALL_MCP_ALLOW_HTTP=1
exec "$APP" -I -m freefall mcp --http $IP:8766
SH
chmod 700 "$HOME/.freefall/remote-mcp.sh"
"$APP" -I - "$PLIST" "$LABEL" "$HOME" <<'PY'
import plistlib, sys
plist, label, home = sys.argv[1:]
with open(plist, "wb") as f:
    plistlib.dump({"Label": label, "ProgramArguments": ["/bin/sh", home + "/.freefall/remote-mcp.sh"],
                   "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 15,
                   "StandardOutPath": home + "/.freefall/remote-mcp.log", "StandardErrorPath": home + "/.freefall/remote-mcp.log"}, f)
PY
if [ "${1:-}" = "--start" ]; then
  # Only the mini's Tailscale address may connect (refused before the token is checked).
  PEER="${FREEFALL_MCP_PEER:-100.75.127.16}"
  CFG="$HOME/.config/freefall/config.toml"
  mkdir -p "$(dirname "$CFG")"; touch "$CFG"; chmod 600 "$CFG"
  grep -q '^mcp_allowed_sources' "$CFG" || printf 'mcp_allowed_sources = ["%s"]   # the Mac mini (Hermes), Tailscale only\n' "$PEER" >> "$CFG"
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  echo "remote link on: http://$IP:8766/mcp (tailnet only, token in the Keychain)"
else
  echo "remote link installed, not started (run with --start after the next Freefall build)"
fi
