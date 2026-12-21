"""Where the remote MCP link may listen: loopback, or this Mac's own Tailscale address. Fork addition.

Tailscale gives each device an address in 100.64.0.0/10 (IPv4) or fd7a:115c:a1e0::/48 (IPv6),
reachable only from the user's own tailnet, never from the public internet (this build never
turns on Funnel). The address must also belong to this Mac.
"""

from __future__ import annotations

import ipaddress
import socket

TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def is_tailnet_ip(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return ip in (TAILNET_V4 if ip.version == 4 else TAILNET_V6)


def is_local(host: str) -> bool:
    """This Mac holds the address (a bind to it succeeds)."""
    host = host.strip("[]")
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, 0))
        except OSError:
            return False
    return True


def allowed_listen_host(host: str) -> bool:
    return host == "127.0.0.1" or (is_tailnet_ip(host) and is_local(host))
