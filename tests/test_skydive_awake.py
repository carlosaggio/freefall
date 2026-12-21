"""Fork: the display stays awake while a task acts (skydive/awake.py), and the helper ends with the task."""

import asyncio
import os

from freefall.skydive.awake import KeepAwake
from test_brain import make


class FakeProc:
    def __init__(self, argv):
        self.argv, self.returncode, self.terminated = argv, None, False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated, self.returncode = True, 0

    def wait(self, timeout=None):
        return self.returncode


def test_caffeinate_is_bound_to_the_brain_and_a_time_limit():
    started = []
    with KeepAwake(120, spawn=lambda argv: started.append(FakeProc(argv)) or started[-1]):
        argv = started[0].argv
        assert argv[:4] == ["/usr/bin/caffeinate", "-d", "-i", "-w"] and argv[4] == str(os.getpid())
        assert argv[5:] == ["-t", "130"]
    assert started[0].terminated


def test_it_ends_even_when_the_task_fails():
    started = []
    try:
        with KeepAwake(10, spawn=lambda argv: started.append(FakeProc(argv)) or started[-1]):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert started[0].terminated


def test_a_live_run_keeps_awake_and_a_dry_run_does_not():
    for dry, expect in ((False, 1), (True, 0)):
        started = []
        brain, *_ = make(['done "x"\n'], dry_run=dry, keep_awake=True, verify_done=False)
        brain.keep_awake_spawn = lambda argv: started.append(FakeProc(argv)) or started[-1]
        asyncio.run(brain.run("x"))
        assert len(started) == expect and all(p.terminated for p in started)


def test_no_caffeinate_on_this_os_is_harmless():
    def missing(argv):
        raise FileNotFoundError(argv[0])

    with KeepAwake(5, spawn=missing):
        pass
