"""Freefall MCP tools. The app is the only live input backend."""

import asyncio
import hmac
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ImageContent, TextContent
from starlette.responses import Response
from pydantic import BaseModel, Field

from ..config import load_config
from ..server import Session, socket_path

Mode = Literal["dry-run", "background", "drive", "guide"]


class LocalHTTP(FastMCP):
    # Fork: peers allowed to connect (exact IP addresses); None = any peer (loopback binding only).
    allowed_sources: list[str] | None = None

    def streamable_http_app(self):
        token = os.environ.get("FREEFALL_MCP_TOKEN", "")
        if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("Set FREEFALL_MCP_TOKEN to a random token (32+ printable ASCII characters, no spaces)")
        expected = ("Bearer " + token).encode()
        allowed = set(self.allowed_sources) if self.allowed_sources is not None else None
        bind = f"{self.settings.host}:{self.settings.port}".encode()
        app = super().streamable_http_app()

        def authenticate(next_app):
            async def handle(scope, receive, send):
                if scope["type"] == "http":
                    hosts = [v for k, v in scope["headers"] if k.lower() == b"host"]
                    if len(hosts) != 1 or hosts[0] != bind:
                        # Fork: DNS rebinding check, the bind address and port exactly (also before auth).
                        return await Response(status_code=421)(scope, receive, send)
                if scope["type"] == "http" and allowed is not None:
                    peer = (scope.get("client") or ("", 0))[0]
                    if peer not in allowed:
                        # Fork: an unlisted peer is refused before its token is looked at.
                        return await Response(status_code=403)(scope, receive, send)
                if scope["type"] == "http":
                    values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
                    if len(values) != 1 or not hmac.compare_digest(values[0], expected):
                        return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(
                            scope, receive, send
                        )
                await next_app(scope, receive, send)

            return handle

        app.add_middleware(authenticate)
        return app


def allow_from() -> list[str] | None:
    """Fork: FREEFALL_MCP_ALLOW_FROM, a comma list of peer addresses checked before the token;
    None when unset (no peer check)."""
    raw = os.environ.get("FREEFALL_MCP_ALLOW_FROM")
    if raw is None:
        return None
    return [p.strip() for p in raw.split(",") if p.strip()]


class Decision(BaseModel):
    name: str
    kind: Literal["predicate", "choice", "score"]
    instructions: str
    options: list[str] | None = None
    levels: int | None = Field(None, ge=2, le=10)


class Bridge:
    def __init__(self):
        self.local = None

    async def close(self):
        if self.local:
            await self.local.close()
            self.local = None

    @staticmethod
    async def _open_windows(path):
        """(reader, writer, token) for the brain's loopback control port, or
        None when no brain is running (missing, stale or malformed endpoint)."""
        try:
            endpoint = json.loads(Path(path).read_text(encoding="utf-8"))
            port, token = int(endpoint["port"]), endpoint["token"]
            if not isinstance(token, str):
                return None
            async with asyncio.timeout(5):
                reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=16 << 20)
        except (OSError, ValueError, KeyError, TypeError, TimeoutError):
            return None
        return reader, writer, token

    async def call(self, op, **args):
        path = socket_path(int(os.getenv("FREEFALL_PORT", "8765")))
        conn = None
        if sys.platform == "win32":
            conn = await self._open_windows(path)
        else:
            try:
                from ..skydive.control_auth import read_token

                reader, writer = await asyncio.open_unix_connection(path, limit=16 << 20)
                conn = reader, writer, read_token(path)
            except (FileNotFoundError, ConnectionRefusedError):
                pass
        if conn is not None:
            reader, writer, token = conn
            request = dict(op=op, **args)
            if token is not None:
                request["token"] = token
            try:
                writer.write(json.dumps(request).encode() + b"\n")
                await writer.drain()
                response = json.loads(await reader.readline())
            finally:
                writer.close()
            # Fork: a running brain whose app is not connected (offline, reconnecting) or that
            # refuses the token is an error, never a silent local dry-run that reports false success.
            if response.get("error") == "unauthorized":
                raise ValueError("app not connected: the brain refused this link's token (restart the link)")
            if response.get("offline"):
                raise ValueError("app not connected: open Freefall, then try again")
            if "error" in response:
                raise ValueError(response["error"])
            if "value" in response:
                await self.close()
                return response["value"]
            raise ValueError("app not connected: no answer from the brain")
        if not self.local:
            self.local = Session(load_config())
        return await self.local.call(op, **args)


def build(bridge=None, host="127.0.0.1", port=8766, *, http=False, allowed_sources=None):
    bridge = bridge or Bridge()

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield {}
        finally:
            await bridge.close()

    # Resolve the SDK lifespan forward reference before settings validation.
    Settings.model_rebuild()
    server = LocalHTTP if http else FastMCP
    m = server(
        "freefall",
        host=host,
        port=port,
        stateless_http=http,
        lifespan=None if http else lifespan,
        # Fork: the DNS-rebinding Host check allows exactly the bind address and port.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=[f"{host}:{port}"])
        if http
        else None,
    )
    if http:
        m.allowed_sources = list(allowed_sources) if allowed_sources is not None else None

    @m.tool()
    async def freefall_observe(fresh: bool = False):
        """Return the latest JPEG, frame sequence, mode, label and task states. During a Drive task, and after it,
        there is a picture only while one of the task's own apps is in front, else a `message` says so. `fresh`: once
        the task has ended, show whatever is in front now."""
        data = await bridge.call("observe", **({"fresh": True} if fresh else {}))
        jpeg = data.pop("jpeg")
        if jpeg is None:
            return [TextContent(type="text", text=json.dumps(data))]
        return [
            TextContent(type="text", text=json.dumps(data)),
            ImageContent(type="image", data=jpeg, mimeType="image/jpeg"),
        ]

    @m.tool()
    async def freefall_run_task(
        text: str,
        mode: Mode | None = None,
        provider: str | None = None,
        decider: str | None = None,
        screenshots: bool | str | None = None,
        job: Literal["ui-test"] | None = None,
        retest: str | None = None,
    ) -> dict:
        """Start a task in `mode`, or in the app's current mode (Background by default; dry-run
        without the app). Poll freefall_task_status with task_id. Drive needs explicit app consent.
        `screenshots`: true saves each step's screenshot (PNG, numbered, named by the action) plus
        run.json and summary.md under ~/Pictures/Freefall/<run-id>/; a folder path (in your home
        folder) puts <run-id>/ there instead. The folder comes back as `screenshots`.
        `job`: "ui-test" tests a web app: `text` says which app and what to look at; every page is visited
        once and the findings go to a file, returned as `feedback` (feedback.json, with feedback.md next to
        it): finding, page, screenshot path, suggested fix. `retest`: the path of an earlier feedback.json;
        the new feedback file marks each of its findings fixed, still present or not checked."""
        args = dict(text=text, mode=mode, provider=provider, decider=decider)
        if screenshots is not None and screenshots is not False:
            args["screenshots"] = screenshots
        if job is not None:
            args["job"] = job
        if retest is not None:
            args["retest"] = retest
        return await bridge.call("run_task", **args)

    @m.tool()
    async def freefall_task_status(id: int) -> dict:
        """Look up one task by the numeric task_id freefall_run_task returned, as `id`: its state,
        notes and outcome ("needs_input" when it ended on a question for the user,
        "completed", "done_some_pages" (a ui-test that left known pages unopened: its notes and feedback file
        name them), "stopped", or null while running). Treat the id as an opaque number. After a reconnect, a brain restart
        or an upgrade an earlier id may be unknown; then its outcome is unavailable, so check
        what actually happened before submitting the task again. An unknown id never answers
        for another task."""
        return await bridge.call("task_status", id=id)

    @m.tool()
    async def freefall_tasks() -> list[dict]:
        """List this session's active, queued, done and stopped tasks. Each has `outcome`:
        "needs_input" (done on a question for the user: bring it back to them), "completed",
        "done_some_pages" (a ui-test that left known pages unopened), "stopped", or null while active or queued."""
        return await bridge.call("tasks")

    @m.tool()
    async def freefall_act(lines: list[str]) -> list[str]:
        """Run validated command lines in order through safety in the current mode. Coordinates are JPEG pixels."""
        return await bridge.call("act", lines=lines)

    @m.tool()
    async def freefall_point(instruction: str) -> list[str]:
        """Hand one short mouse step, e.g. 'Click the "Apply" button', to the pointer lane (Dexter).
        Its clicks, moves and scrolls run through safety in the current mode. Needs FREEFALL_POINTER
        and a client capturing one target app."""
        instruction = instruction.strip()
        if not instruction:
            # Otherwise the empty line reaches the command parser and comes back
            # as "invalid command batch", which names neither the tool nor the argument.
            raise ValueError("point needs an instruction, e.g. 'Click the \"Apply\" button'")
        quoted = instruction.replace("\\", "\\\\").replace('"', '\\"')
        return await bridge.call("act", lines=[f'point "{quoted}"'])

    @m.tool()
    async def freefall_decide(questions: list[Decision]) -> list[dict]:
        """Ask predicate, choice (options) or score (levels) questions about the screen without acting."""
        return await bridge.call("decide", questions=[q.model_dump() for q in questions])

    @m.tool()
    async def freefall_resume(approval_id: str, approve: bool) -> dict:
        """Fork (approval = "hermes"): answer a task that ended with outcome "needs_approval". With
        approve true, exactly that one action runs, once, only if its app and target are unchanged.
        Anything else refuses. A "needs_carlos" outcome (password, sign-in, a system dialog) cannot be
        approved here: Carlos does it on the Mac."""
        return await bridge.call("resume", approval_id=approval_id, approve=approve)

    @m.tool()
    async def freefall_stop() -> dict:
        """Cancel the current task and pending commands. A fresh frame is required to resume."""
        return await bridge.call("stop")

    @m.tool()
    async def freefall_set_mode(mode: Mode) -> dict:
        """Select a supported input mode while idle. Only the app can grant drive consent."""
        return await bridge.call("set_mode", mode=mode)

    return m


def run(http):
    if not http:
        return build().run()
    # Fork (carlos/skydive-grade): MCP over stdio only. The brain runs under the
    # user's own account, so no listening port is opened for MCP.
    if os.environ.get("FREEFALL_MCP_ALLOW_HTTP") != "1":
        raise ValueError("MCP over HTTP is off in this build; use `freefall mcp` over stdio")
    host, port = http.rsplit(":", 1)
    # Fork: loopback, or this Mac's own Tailscale address (Hermes on the Mac mini), never anything else.
    from ..skydive.tailnet import allowed_listen_host

    if not allowed_listen_host(host):
        raise ValueError("MCP HTTP requires 127.0.0.1 or this Mac's own Tailscale address")
    env_sources = allow_from()
    sources = env_sources if env_sources is not None else list(getattr(load_config(), "mcp_allowed_sources", []) or [])
    if host != "127.0.0.1" and not sources:
        raise ValueError(
            "a Tailscale binding needs FREEFALL_MCP_ALLOW_FROM or mcp_allowed_sources (the peers' Tailscale addresses)"
        )

    async def serve_http():
        # A shared local brain must survive individual stateless HTTP requests.
        bridge = Bridge()
        try:
            await build(
                bridge, host, int(port), http=True, allowed_sources=sources if sources else None
            ).run_streamable_http_async()
        finally:
            await bridge.close()

    asyncio.run(serve_http())
