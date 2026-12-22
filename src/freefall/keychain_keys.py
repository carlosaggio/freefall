"""Fork (carlos/drive-10x): the Anthropic key from a macOS Keychain item, read by the brain itself.

Freefall.app hands its brain only the keys saved under its own Keychain service and strips any other
`*_API_KEY` from the brain's environment. Carlos keeps the key funded by his plan's API credit in one
Keychain item shared by his workers (`anthropic_keychain_service`, the fork default below). When the
brain starts without ANTHROPIC_API_KEY, it reads that item with `/usr/bin/security` and puts the value
in its own environment only: never in arguments, files, logs or the WebSocket, and never in a model's
context (the key reaches only api.anthropic.com in the x-api-key header).

The service name is not a secret; the value is. Nothing here prints or returns the value to a caller
that could log it: `load_anthropic_key` returns only where the key came from.
"""

from __future__ import annotations

import os
import subprocess
import sys

ENV = "ANTHROPIC_API_KEY"
SECURITY = "/usr/bin/security"
# The first read can show macOS's Keychain "allow" prompt for the person at the Mac; give them time.
TIMEOUT_S = 30.0


def _read(service: str, run=subprocess.run) -> str | None:
    try:
        r = run(
            [SECURITY, "find-generic-password", "-s", service, "-w"],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(r, "returncode", 1) != 0:
        return None
    value = (r.stdout or "").strip()
    # One line, printable, no spaces: anything else is not a key and is not used.
    if not value or any(c.isspace() for c in value) or not value.isprintable():
        return None
    return value


def load_anthropic_key(cfg, run=subprocess.run, platform: str | None = None) -> str | None:
    """Put the Keychain item's value in ANTHROPIC_API_KEY when no Anthropic key is set.

    Returns a note for the log (never the value), or None when nothing was done."""
    service = str(getattr(cfg, "anthropic_keychain_service", "") or "").strip()
    if not service or (platform or sys.platform) != "darwin":
        return None
    if cfg.api_key("anthropic"):
        return None
    value = _read(service, run)
    if value is None:
        return f"no Anthropic key in the Keychain item {service!r}; Anthropic routes are skipped"
    os.environ[ENV] = value
    return f"Anthropic key from the Keychain item {service!r}"
