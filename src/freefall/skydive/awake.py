"""Keep the display awake while a task acts. Fork addition (carlos/skydive-grade).

`/usr/bin/caffeinate -d -i -w <brain pid> -t <limit>`: started by the brain itself when a live run
begins and ended when it ends (also on an error or a cancel). It ends by itself if the brain exits
(-w) or after the task's time limit plus a margin (-t). Only the process Freefall started is ever
signalled, through its own handle. Where caffeinate does not exist, nothing happens.
"""

from __future__ import annotations

import os
import subprocess
from typing import Callable

CAFFEINATE = "/usr/bin/caffeinate"
MARGIN_S = 10


def _spawn(argv: list[str]):
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class KeepAwake:
    def __init__(self, limit_s: float, spawn: Callable[[list[str]], object] | None = None):
        self.limit_s = max(1, int(limit_s))
        self.spawn = spawn or _spawn
        self.proc = None

    def __enter__(self) -> "KeepAwake":
        argv = [CAFFEINATE, "-d", "-i", "-w", str(os.getpid()), "-t", str(self.limit_s + MARGIN_S)]
        try:
            self.proc = self.spawn(argv)
        except (OSError, ValueError):
            self.proc = None
        return self

    def __exit__(self, *exc) -> None:
        p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                pass
