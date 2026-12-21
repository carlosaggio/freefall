"""Remote approval with one-time codes. Fork addition (carlos/skydive-grade).

When Freefall runs under MCP (Hermes), nobody sits at the Mac to answer the
on-screen confirmation. In remote-approval mode every line the safety gate
wants confirmed produces a fresh one-time code, and the line runs only when
that exact code comes back through the approval channel. The principle is
Opensky's (app/headless/approve.js, MIT): approval comes from a channel the
model and the agent cannot answer, and each prompt has a new code, so
nothing typed before it appeared counts.

- The code goes out through `Channel.deliver` (e.g. later, WhatsApp via the
  Hermes door) and the reply comes back through `Channel.replies`. It is
  never returned to the MCP caller, never logged and never put in the
  model's context.
- A code is bound to one pending action (its id and a digest of the line),
  single use, expires after `ttl_s`, allows `max_attempts` wrong replies, and
  is compared in constant time. A wrong, late or missing answer is "no".
- `StubChannel` is the only channel built here: it keeps the outbox and an
  inbox in memory (tests, the benchmark, a dry run). The WhatsApp delivery is
  not built here.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass, field
from typing import Protocol

from ..commands import Command, describe_command

CODE_DIGITS = 6


@dataclass(frozen=True)
class ApprovalRequest:
    request_id: str
    summary: str  # what the action does, untrusted app text quoted by describe_command
    reason: str  # why the gate asks
    code: str  # the one-time code; only the channel sees it
    expires_at: float  # time.monotonic()


class Channel(Protocol):
    async def deliver(self, req: ApprovalRequest) -> None: ...

    async def replies(self, request_id: str) -> "asyncio.Queue[str]": ...


class StubChannel:
    """In-memory channel: `outbox` holds what would be sent; `reply()` plays
    the human's answer. Used by tests and the benchmark; sends nothing."""

    def __init__(self) -> None:
        self.outbox: list[ApprovalRequest] = []
        self._queues: dict[str, asyncio.Queue[str]] = {}

    async def deliver(self, req: ApprovalRequest) -> None:
        self.outbox.append(req)

    async def replies(self, request_id: str) -> asyncio.Queue[str]:
        return self._queues.setdefault(request_id, asyncio.Queue())

    def reply(self, request_id: str, text: str) -> None:
        self._queues.setdefault(request_id, asyncio.Queue()).put_nowait(text)


@dataclass
class RemoteApprover:
    """`confirm` callable for SafetyGate(confirm=...)."""

    channel: Channel
    ttl_s: float = 120.0
    max_attempts: int = 3
    clock: object = time.monotonic
    pending: dict[str, str] = field(default_factory=dict)  # request id -> digest of the line
    log: list[tuple[str, str]] = field(default_factory=list)  # (request id, outcome); never the code

    @staticmethod
    def new_code() -> str:
        return f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"

    async def __call__(self, cmd: Command, verdict) -> bool:
        request_id = secrets.token_hex(8)
        code = self.new_code()
        digest = hashlib.sha256(cmd.raw.encode()).hexdigest()
        expires = self.clock() + self.ttl_s  # type: ignore[operator]
        req = ApprovalRequest(request_id, describe_command(cmd), getattr(verdict, "reason", ""), code, expires)
        self.pending[request_id] = digest
        try:
            try:
                await self.channel.deliver(req)
            except Exception:
                self.log.append((request_id, "not delivered"))
                return False
            queue = await self.channel.replies(request_id)
            attempts = 0
            while attempts < self.max_attempts:
                left = expires - self.clock()  # type: ignore[operator]
                if left <= 0:
                    self.log.append((request_id, "expired"))
                    return False
                try:
                    async with asyncio.timeout(left):
                        answer = await queue.get()
                except TimeoutError:
                    self.log.append((request_id, "expired"))
                    return False
                from .door_channel import DENY

                if answer == DENY:  # the channel said no (or could not ask): no at once
                    self.log.append((request_id, "denied"))
                    return False
                attempts += 1
                # Still the same action (nothing swapped the pending line).
                if self.pending.get(request_id) != digest:
                    self.log.append((request_id, "stale"))
                    return False
                if hmac.compare_digest(str(answer).strip().encode(), code.encode()):
                    self.log.append((request_id, "approved"))
                    return True
            self.log.append((request_id, "too many wrong codes"))
            return False
        finally:
            self.pending.pop(request_id, None)  # single use, whatever happened


def approver_for(session) -> RemoteApprover:
    """The session's remote approver. Its channel is whatever was plugged in
    (`session.approval_channel`), else the Hermes door when its socket is there
    (door_channel.py), else a StubChannel, which delivers nowhere, so every
    confirmation expires and counts as no."""
    approver = getattr(session, "remote_approver", None)
    if approver is None:
        from .door_channel import DoorChannel, door_socket

        channel = getattr(session, "approval_channel", None)
        if channel is None:
            sock = door_socket()
            channel = DoorChannel(sock) if sock is not None else StubChannel()
        approver = RemoteApprover(channel)
        session.remote_approver = approver
    return approver
