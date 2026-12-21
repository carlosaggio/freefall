"""Control socket hardening for running under the user's own macOS account.

Fork addition (carlos/skydive-grade). Upstream's Unix control socket lives in
a private 0700 folder, which keeps other users out but lets any process of the
same user drive the brain. Here, on macOS and Linux:

- the peer's uid is read from the kernel (LOCAL_PEERCRED on macOS,
  SO_PEERCRED on Linux) and must equal the brain's own uid;
- every request must carry the per-session token. The brain makes a fresh
  random token when it starts and writes it to `control-<port>.token` (0600,
  in the same 0700 folder) for `freefall mcp` to read. A process that cannot
  read the user's files cannot drive the brain, and a token from an earlier
  brain stops working when the brain restarts.
"""

from __future__ import annotations

import os
import secrets
import socket
import struct
import sys
from pathlib import Path

LOCAL_PEERCRED = 0x001  # <sys/un.h>, level SOL_LOCAL (0)
SOL_LOCAL = 0


def peer_uid(sock: socket.socket) -> int | None:
    """The uid of the process at the other end of a Unix socket, or None."""
    try:
        if sys.platform == "darwin":
            # struct xucred { u_int cr_version; uid_t cr_uid; short cr_ngroups; gid_t cr_groups[16]; }
            raw = sock.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, struct.calcsize("IIh16I"))
            return struct.unpack_from("II", raw)[1]
        if hasattr(socket, "SO_PEERCRED"):
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            return struct.unpack("3i", raw)[1]
    except OSError:
        return None
    return None


def token_path(sock_path: str | Path) -> Path:
    p = Path(sock_path)
    return p.with_name(p.stem + ".token")


def new_token(sock_path: str | Path) -> str:
    """Make and store a fresh token (0600). Returns it."""
    token = secrets.token_hex(32)
    path = token_path(sock_path)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token)
    os.replace(tmp, path)
    return token


def read_token(sock_path: str | Path) -> str | None:
    path = token_path(sock_path)
    try:
        st = path.lstat()
        if not path.is_file() or st.st_uid != os.getuid() or st.st_mode & 0o077:
            return None
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def guarded(hub, token: str):
    """A start_unix_server callback: refuse another uid, then require the token."""

    async def handle(reader, writer):
        sock = writer.get_extra_info("socket")
        uid = peer_uid(sock) if sock is not None else None
        if uid is None or uid != os.getuid():
            writer.close()
            return
        await hub.control(reader, writer, token=token)

    return handle
