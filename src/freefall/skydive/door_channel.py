"""The Hermes door as the approval channel (ed-platform TSK-F01-137). Fork addition.

The door listens on a Unix socket only Carlos's own user can open
(`~/Library/Application Support/Ed2/door/approve.sock`, or FREEFALL_APPROVAL_SOCKET).
`deliver` sends the action and the one-time code there; the door posts one line to
Carlos's own WhatsApp chat and answers approved only when he typed
'freefall: ok <code>' there within two minutes. The code then comes back into the
approver's queue, which compares it again; a no, a timeout, a missing door or any
error puts DENY there, and the approver says no at once.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

DEFAULT = Path.home() / "Library" / "Application Support" / "Ed2" / "door" / "approve.sock"
DENY = "\0deny"


def door_socket() -> Path | None:
    p = Path(os.environ.get("FREEFALL_APPROVAL_SOCKET") or DEFAULT)
    try:
        st = p.lstat()
    except OSError:
        return None
    return p if st.st_uid == os.getuid() else None


class DoorChannel:
    def __init__(self, path: str | Path, timeout_s: float = 150.0):
        self.path = Path(path)
        self.timeout_s = timeout_s
        self._queues: dict[str, asyncio.Queue[str]] = {}
        self._tasks: set[asyncio.Task] = set()

    async def replies(self, request_id: str) -> asyncio.Queue[str]:
        return self._queues.setdefault(request_id, asyncio.Queue())

    async def deliver(self, req) -> None:
        queue = await self.replies(req.request_id)
        summary = req.summary if not req.reason else f"{req.summary} ({req.reason})"

        async def ask() -> None:
            answer = DENY
            try:
                async with asyncio.timeout(self.timeout_s):
                    reader, writer = await asyncio.open_unix_connection(str(self.path))
                    try:
                        writer.write((json.dumps({"summary": summary[:400], "code": req.code}) + "\n").encode())
                        await writer.drain()
                        got = json.loads(await reader.readline() or b"{}")
                    finally:
                        writer.close()
                if isinstance(got, dict) and got.get("approved") is True:
                    answer = req.code
            except (OSError, ValueError, TimeoutError):
                pass
            queue.put_nowait(answer)

        task = asyncio.create_task(ask())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
