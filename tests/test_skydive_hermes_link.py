"""Fork: the Hermes link. Remote approval with one-time codes, the control
socket's uid and token checks, MCP over stdio only, and Dry-run as the MCP
default. No network, no real channel."""

import asyncio
import os
import socket
import sys

import pytest

from freefall.commands import parse_line
from freefall.safety.gate import SafetyGate, Verdict
from freefall.skydive import control_auth
from freefall.skydive.approver import RemoteApprover, StubChannel, approver_for

SEND = parse_line("click 10 10", width=100, height=100)


def _approve(answer_with, **kw):
    ch = StubChannel()
    ap = RemoteApprover(ch, **kw)

    async def go():
        task = asyncio.create_task(ap(SEND, Verdict("confirm", "risk 0.9")))
        while not ch.outbox:
            await asyncio.sleep(0)
        req = ch.outbox[-1]
        for a in answer_with(req):
            ch.reply(req.request_id, a)
        return await task, req

    return asyncio.run(go()), ap


def test_the_right_code_approves_once():
    (ok, req), ap = _approve(lambda r: [r.code])
    assert ok and len(req.code) == 6 and req.code.isdigit()
    assert ap.pending == {}  # single use
    assert ap.log[-1][1] == "approved" and req.code not in str(ap.log)


def test_a_wrong_code_is_no():
    (ok, _), _ = _approve(lambda r: ["000000" if r.code != "000000" else "111111"] * 3)
    assert not ok


def test_one_wrong_then_right_within_attempts():
    (ok, _), _ = _approve(lambda r: ["x", r.code])
    assert ok


def test_too_many_wrong_codes_is_no_even_if_right_comes_later():
    (ok, _), ap = _approve(lambda r: ["a", "b", "c", r.code])
    assert not ok and ap.log[-1][1] == "too many wrong codes"


def test_no_answer_expires_as_no():
    (ok, _), ap = _approve(lambda r: [], ttl_s=0.05)
    assert not ok and ap.log[-1][1] == "expired"


def test_each_prompt_gets_a_fresh_code():
    codes = {RemoteApprover.new_code() for _ in range(50)}
    assert len(codes) > 40


def test_the_code_never_reaches_the_gate_verdict_or_the_model():
    ch = StubChannel()
    gate = SafetyGate(None, live=True, confirm=RemoteApprover(ch, ttl_s=0.05))
    v = asyncio.run(gate.finalize(SEND, Verdict("confirm", "risk 0.9")))
    assert v.action == "deny" and ch.outbox
    assert ch.outbox[0].code not in v.reason


def test_default_channel_delivers_nowhere_so_confirmations_are_denied(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_APPROVAL_SOCKET", str(tmp_path / "no-door.sock"))

    class S:
        pass

    s = S()
    ap = approver_for(s)
    assert isinstance(ap.channel, StubChannel) and approver_for(s) is ap


# ------------------------------------------------------------- control socket


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")
def test_peer_uid_is_read_from_the_kernel():
    a, b = socket.socketpair(socket.AF_UNIX)
    try:
        assert control_auth.peer_uid(a) == os.getuid()
    finally:
        a.close()
        b.close()


def test_token_file_is_private_and_fresh(tmp_path):
    sock = tmp_path / "control-8765.sock"
    t1 = control_auth.new_token(sock)
    assert control_auth.read_token(sock) == t1
    assert (control_auth.token_path(sock).stat().st_mode & 0o777) == 0o600
    t2 = control_auth.new_token(sock)
    assert t1 != t2 and control_auth.read_token(sock) == t2
    control_auth.token_path(sock).chmod(0o644)
    assert control_auth.read_token(sock) is None  # readable by others: not trusted


class _Hub:
    def __init__(self):
        self.calls = []

    async def control(self, reader, writer, *, token=None):
        self.calls.append(token)
        writer.close()


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")
def test_guarded_handler_passes_the_token_and_refuses_another_uid(monkeypatch):
    hub = _Hub()
    handle = control_auth.guarded(hub, "tok")

    class W:
        def __init__(self, sock):
            self.sock, self.closed = sock, False

        def get_extra_info(self, name):
            return self.sock

        def close(self):
            self.closed = True

    a, b = socket.socketpair(socket.AF_UNIX)
    try:
        asyncio.run(handle(None, W(a)))
        assert hub.calls == ["tok"]
        monkeypatch.setattr(control_auth, "peer_uid", lambda s: os.getuid() + 1)
        w = W(a)
        asyncio.run(handle(None, w))
        assert hub.calls == ["tok"] and w.closed
    finally:
        a.close()
        b.close()


def test_hub_control_refuses_a_request_without_the_token():
    from freefall.server import Hub
    from freefall.config import Config

    hub = Hub(Config())

    class R:
        async def readline(self):
            return b'{"op": "tasks"}\n'

    class W:
        def __init__(self):
            self.data = b""

        def write(self, d):
            self.data += d

        async def drain(self):
            pass

        def close(self):
            pass

    w = W()
    asyncio.run(hub.control(R(), w, token="secret"))
    assert b"unauthorized" in w.data


# ----------------------------------------------------------------------- MCP


def test_mcp_http_is_refused(monkeypatch):
    from freefall import mcp

    monkeypatch.delenv("FREEFALL_MCP_ALLOW_HTTP", raising=False)
    with pytest.raises(ValueError, match="stdio"):
        mcp.run("127.0.0.1:8766")


def test_mcp_run_task_defaults_to_dry_run(monkeypatch):
    from freefall.config import Config
    from freefall.server.session import Session

    s = Session(Config())
    seen = {}

    async def start(**kw):
        seen.update(kw)
        return {"task_id": 1}

    monkeypatch.setattr(s, "start", start)
    s.local = False
    asyncio.run(s.call("run_task", text="open notes"))
    assert seen["mode"] == "dry-run"
    asyncio.run(s.call("run_task", text="open notes", mode="background"))
    assert seen["mode"] == "background"
