"""Fork: the Hermes door channel for remote approvals (skydive/door_channel.py). A fake door on a temp Unix socket."""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

from freefall.commands import parse_line
from freefall.safety.gate import Verdict
from freefall.skydive.approver import RemoteApprover, approver_for, StubChannel
from freefall.skydive.door_channel import DoorChannel, door_socket

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")
SEND = parse_line("click 10 10", width=100, height=100)


def with_door(answer):
    """Run a fake door that answers {"approved": answer(request)}; returns (approved, requests seen)."""
    d = Path(tempfile.mkdtemp(dir="/tmp"))
    os.chmod(d, 0o700)
    path = d / "approve.sock"
    seen = []

    async def go():
        async def handle(r, w):
            req = json.loads(await r.readline())
            seen.append(req)
            w.write((json.dumps({"approved": answer(req)}) + "\n").encode())
            await w.drain()
            w.close()

        server = await asyncio.start_unix_server(handle, str(path))
        async with server:
            ap = RemoteApprover(DoorChannel(path), ttl_s=5)
            return await ap(SEND, Verdict("confirm", "risk 0.9"))

    return asyncio.run(go()), seen


def test_the_door_approves_only_with_the_code_it_was_given():
    ok, seen = with_door(lambda req: True)
    assert ok and len(seen) == 1 and seen[0]["code"].isdigit() and len(seen[0]["code"]) == 6
    assert "click" in seen[0]["summary"]


def test_a_door_no_is_no_at_once():
    ok, _ = with_door(lambda req: False)
    assert not ok


def test_no_door_is_no(tmp_path):
    ap = RemoteApprover(DoorChannel(tmp_path / "missing.sock"), ttl_s=1)
    assert asyncio.run(ap(SEND, Verdict("confirm", "x"))) is False


def test_approver_for_uses_the_door_when_its_socket_is_there(tmp_path, monkeypatch):
    class S:
        pass

    monkeypatch.setenv("FREEFALL_APPROVAL_SOCKET", str(tmp_path / "none.sock"))
    assert isinstance(approver_for(S()).channel, StubChannel)
    sock = tmp_path / "approve.sock"
    sock.touch()
    monkeypatch.setenv("FREEFALL_APPROVAL_SOCKET", str(sock))
    assert door_socket() == sock
    assert isinstance(approver_for(S()).channel, DoorChannel)
