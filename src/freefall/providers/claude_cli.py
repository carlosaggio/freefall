"""Plan with the user's Claude subscription through the official `claude` CLI.

Fork addition (carlos/skydive-grade). The same pattern as `chatgpt.py`, which
drives the official Codex CLI: Freefall never reads, copies or forwards the
CLI's sign-in. It runs the unmodified `claude` program, signed in by the user
in the usual way, in print mode with stream-json on both sides:

    claude -p --input-format stream-json --output-format stream-json
           --include-partial-messages --verbose --tools "" ...

Lockdown, per process:
- no built-in tools (`--tools ""`), no MCP servers (`--strict-mcp-config`
  with an empty config), no slash commands or skills, no settings files
  (`--setting-sources ""`), no saved session, and the working folder is a
  private empty folder;
- the environment is trimmed to what the CLI needs to run and reach the
  network. ANTHROPIC_API_KEY and every other key variable are removed, so the
  CLI always uses the subscription sign-in, never an API key;
- the reply is text only: command lines, which the brain parses and passes
  through the safety gate like any other provider's.

Speed: a cold `claude` start costs about a second, so after each turn a spare
process is started for the next one (same model, effort and system prompt)
and waits, with nothing sent, until it is needed. `warm()` starts the first
spare when a session opens. One spare at most; it is closed with the provider.

Specs: `claude-cli:<model>` (also `claude-code:<model>`), e.g.
`claude-cli:sonnet`, `claude-cli:haiku@low`, `claude-cli:sonnet@medium`. The effort is the
@suffix, else FREEFALL_CLAUDE_EFFORT, else low.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections import deque
from glob import glob
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Sequence

from .base import Delta, Frame, Message, ProviderError, StreamTiming, ToolSpec
from .chatgpt import _SYSTEM_PATH, _path_dirs, _safe_owner, ownership_issue, trusted_executable

INSTALL_HINT = (
    "Freefall could not find a trusted Claude Code CLI (`claude`). Install it from "
    "https://claude.com/claude-code, sign in once with `claude`, then try again."
)
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Removed from the CLI's environment so it never bills an API key.
_KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")
_ENV_KEEP = {
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TMPDIR",
    "LANG",
    "TERM",
    "CLAUDE_CONFIG_DIR",  # which of the user's own accounts (claude / claude-work)
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "all_proxy",
    "__CF_USER_TEXT_ENCODING",
}


def _candidate_dirs(home: Path) -> list[str]:
    dirs = [
        str(home / ".local/bin"),
        str(home / ".claude/local"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home / ".npm-global/bin"),
        str(home / ".bun/bin"),
        str(home / ".volta/bin"),
    ]
    dirs += sorted(glob(str(home / ".nvm/versions/node/*/bin")), reverse=True)
    return dirs


def find_claude(config: Any = None, env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    """Absolute path to a trusted `claude` executable, or None. Looks only; never installs.
    An explicit `claude_bin` / FREEFALL_CLAUDE_BIN must be an absolute trusted path."""
    if ownership_issue():
        return None
    env = os.environ if env is None else env
    explicit = (getattr(config, "claude_bin", "") or env.get("FREEFALL_CLAUDE_BIN") or "").strip()
    if explicit:
        p = os.path.expanduser(explicit)
        return trusted_executable(p) if os.path.isabs(p) else None
    seen: set[str] = set()
    for folder in [*_candidate_dirs(home or Path.home()), *_path_dirs(env)]:
        if folder in seen or not _safe_owner(Path(folder)):
            continue
        seen.add(folder)
        found = trusted_executable(os.path.join(folder, "claude"))
        if found:
            return found
    return None


def child_env(claude: str, env: dict[str, str] | None = None, home: Path | None = None) -> dict[str, str]:
    """A trimmed environment: no API keys, PATH of trusted folders only."""
    env = os.environ if env is None else env
    out = {k: v for k, v in env.items() if (k in _ENV_KEEP or k.startswith("LC_")) and k not in _KEY_VARS}
    folders = [
        os.path.dirname(claude),
        os.path.dirname(os.path.realpath(claude)),
        *_candidate_dirs(home or Path.home()),
        *_SYSTEM_PATH,
    ]
    path: list[str] = []
    for f in folders:
        if f not in path and os.path.isdir(f) and _safe_owner(Path(f)):
            path.append(f)
    out["PATH"] = os.pathsep.join(path)
    return out


def launch_argv(claude: str, model: str, effort: str, system: str) -> list[str]:
    argv = [
        claude,
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--include-partial-messages",
        "--verbose",
        "--tools",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--disable-slash-commands",
        "--setting-sources",
        "",
        "--no-session-persistence",
        "--system-prompt",
        system,
    ]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    return argv


def user_message(messages: Sequence[Message], images: Sequence[Frame]) -> tuple[str, dict]:
    """(system prompt, one stream-json user message). Images inline, never to disk."""
    system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
    convo = [m for m in messages if m.role != "system" and m.content]
    text = convo[0].content if len(convo) == 1 else "\n\n".join(f"[{m.role}]\n{m.content}" for m in convo)
    content: list[dict] = [
        {"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}} for f in images
    ]
    content.append({"type": "text", "text": text or "Look at the screen and choose the next commands."})
    return system, {"type": "user", "message": {"role": "user", "content": content}}


class CliProcess:
    """One `claude -p` child speaking stream-json on its stdio."""

    def __init__(self, argv: list[str], env: dict[str, str] | None, cwd: str | None):
        self.argv, self.env, self.cwd = argv, env, cwd
        self.proc: asyncio.subprocess.Process | None = None
        self._err: deque[str] = deque(maxlen=20)
        self._err_task: asyncio.Task | None = None

    async def start(self) -> "CliProcess":
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.argv,
                cwd=self.cwd,
                env=self.env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=32 * 1024 * 1024,
            )
        except OSError as exc:
            raise ProviderError(f"could not start the Claude CLI ({exc.strerror or exc})") from exc
        self._err_task = asyncio.create_task(self._drain())
        return self

    async def _drain(self) -> None:
        assert self.proc and self.proc.stderr
        while line := await self.proc.stderr.readline():
            self._err.append(line.decode("utf-8", "replace").rstrip())

    def stderr_tail(self) -> str:
        from ..redact import redact

        return redact(" | ".join(list(self._err)[-3:])[-400:])

    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def send(self, msg: dict) -> None:
        if not self.proc or not self.proc.stdin or self.proc.stdin.is_closing():
            raise ProviderError("the Claude CLI is not running")
        self.proc.stdin.write((json.dumps(msg, separators=(",", ":")) + "\n").encode())
        try:
            await self.proc.stdin.drain()
            self.proc.stdin.close()  # one turn per process: end of input
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ProviderError("the Claude CLI closed its input") from exc

    async def recv(self) -> dict | None:
        assert self.proc and self.proc.stdout
        while True:
            try:
                line = await self.proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                continue
            if not line:
                return None
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                return msg

    async def close(self) -> None:
        p = self.proc
        if p is None or p.returncode is not None:
            if self._err_task:
                self._err_task.cancel()
            return
        try:
            if p.stdin and not p.stdin.is_closing():
                p.stdin.close()
            async with asyncio.timeout(2):
                await p.wait()
        except (TimeoutError, ProcessLookupError, OSError):
            try:
                p.kill()
                await p.wait()
            except ProcessLookupError:
                pass
        if self._err_task:
            self._err_task.cancel()


Factory = Callable[[list[str], "dict[str, str] | None", "str | None"], CliProcess]


class ClaudeCliProvider:
    """Plans with the user's Claude subscription through their own `claude` CLI."""

    supports_images = True
    supports_audio_in = False
    coordinate_space = "pixels"

    def __init__(
        self,
        model: str = "",
        *,
        claude_bin: str | None = None,
        effort: str = "low",
        workdir: str | None = None,
        process_factory: Factory | None = None,
        env: dict[str, str] | None = None,
        turn_timeout_s: float = 90.0,
        keep_spare: bool = True,
    ):
        self.model = "" if model in ("", "default") else model
        self.name = f"claude-cli:{self.model or 'default'}"
        if effort not in EFFORTS:
            raise ProviderError(f"unknown Claude effort {effort!r}; one of {', '.join(EFFORTS)}")
        self.claude_bin = claude_bin
        self.effort = effort
        self.workdir = workdir
        self._factory = process_factory or CliProcess
        self._env = env
        self.turn_timeout_s = turn_timeout_s
        self.keep_spare = keep_spare
        self._spare: tuple[str, CliProcess] | None = None  # (system prompt, started process)
        self._spare_task: asyncio.Task | None = None
        self._last_system: str | None = None
        self.timing = StreamTiming()
        self.cold_starts = 0  # processes started on the critical path (no spare ready)

    def _argv(self, system: str) -> list[str]:
        if not self.claude_bin:
            raise ProviderError(ownership_issue() or INSTALL_HINT)
        return launch_argv(self.claude_bin, self.model, self.effort, system)

    def _cwd(self) -> str | None:
        if self.workdir:
            Path(self.workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
        return self.workdir

    async def _spawn(self, system: str) -> CliProcess:
        argv = self._argv(system)
        env = self._env if self._env is not None else child_env(argv[0])
        return await self._factory(argv, env, self._cwd()).start()

    async def _take(self, system: str) -> CliProcess:
        if self._spare_task is not None:
            try:
                await self._spare_task
            except Exception:
                pass
            self._spare_task = None
        spare, self._spare = self._spare, None
        if spare is not None:
            if spare[0] == system and spare[1].alive():
                return spare[1]
            await spare[1].close()
        self.cold_starts += 1
        return await self._spawn(system)

    def _prestart(self, system: str) -> None:
        if not self.keep_spare or self._spare is not None or self._spare_task is not None:
            return

        async def go() -> None:
            self._spare = (system, await self._spawn(system))

        self._spare_task = asyncio.create_task(go())

    async def warm(self, system: str | None = None) -> None:
        """Start a spare process now (nothing is sent). Needs the system prompt
        it will plan with: the last one used, or the one given."""
        system = system if system is not None else self._last_system
        if system is not None:
            self._prestart(system)
            try:
                await self._spare_task  # type: ignore[misc]
            except Exception:
                pass
            finally:
                self._spare_task = None

    async def close(self) -> None:
        if self._spare_task is not None:
            self._spare_task.cancel()
            self._spare_task = None
        if self._spare is not None:
            await self._spare[1].close()
            self._spare = None

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        system, msg = user_message(messages, images)
        self._last_system = system
        proc = await self._take(system)
        offset = 0
        try:
            await proc.send(msg)
            self.timing.mark_headers()
            # The next turn's process starts while this one answers.
            self._prestart(system)
            async with asyncio.timeout(self.turn_timeout_s):
                while True:
                    ev = await proc.recv()
                    if ev is None:
                        raise ProviderError(f"the Claude CLI ended without a result: {proc.stderr_tail()}")
                    kind = ev.get("type")
                    if kind == "stream_event":
                        e = ev.get("event") or {}
                        d = e.get("delta") or {}
                        if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                            text = d.get("text") or ""
                            if text:
                                self.timing.mark_token()
                                yield Delta(text, offset)
                                offset += len(text)
                        elif e.get("type") == "message_delta":
                            if (d.get("stop_reason") or "") == "max_tokens":
                                self.timing.truncated = True
                    elif kind == "assistant" and offset == 0:
                        # No partial messages (older CLI): the whole reply at once.
                        for block in (ev.get("message") or {}).get("content") or []:
                            if block.get("type") == "text" and block.get("text"):
                                self.timing.mark_token()
                                yield Delta(block["text"], offset)
                                offset += len(block["text"])
                    elif kind == "result":
                        usage = ev.get("usage") or {}
                        self.timing.input_tokens = usage.get("input_tokens")
                        self.timing.output_tokens = usage.get("output_tokens")
                        if ev.get("is_error"):
                            detail = str(ev.get("result") or ev.get("subtype") or "error")[:300]
                            raise ProviderError(f"the Claude CLI reported an error: {detail}")
                        break
        except TimeoutError as exc:
            raise ProviderError(f"the Claude CLI did not answer within {self.turn_timeout_s:.0f} s") from exc
        finally:
            self.timing.mark_done()
            await proc.close()


def create(model: str, config: Any) -> ClaudeCliProvider:
    """`claude-cli:<model>[@<effort>]`; without @effort, FREEFALL_CLAUDE_EFFORT or low."""
    model, _, effort = model.partition("@")
    effort = (effort or os.environ.get("FREEFALL_CLAUDE_EFFORT") or "low").strip().lower()
    return ClaudeCliProvider(model, claude_bin=find_claude(config), effort=effort)
