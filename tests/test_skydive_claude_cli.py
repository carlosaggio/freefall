"""Fork: the claude-cli provider plans on the user's Claude subscription through
the official `claude` CLI. No real CLI or model is called here: a fake process
replays recorded stream-json events."""

import asyncio
import base64
import json
import os

import pytest

from freefall.providers import get_provider
from freefall.providers.base import Message, ProviderError
from freefall.providers.claude_cli import ClaudeCliProvider, child_env, launch_argv, user_message
from freefall.types import Frame


def events(text_chunks, *, error=False):
    out = [{"type": "system", "subtype": "init"}]
    for t in text_chunks:
        out.append(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": t}},
            }
        )
    out.append({"type": "result", "is_error": error, "result": "boom" if error else "", "usage": {"input_tokens": 9}})
    return out


class FakeProc:
    started = []

    def __init__(self, argv, env, cwd, script=None):
        self.argv, self.env, self.cwd = argv, env, cwd
        self.sent = []
        self.script = list(script or [])
        self.closed = False

    async def start(self):
        FakeProc.started.append(self)
        return self

    def alive(self):
        return not self.closed

    async def send(self, msg):
        self.sent.append(msg)

    async def recv(self):
        return self.script.pop(0) if self.script else None

    async def close(self):
        self.closed = True

    def stderr_tail(self):
        return ""


def provider(script_per_proc, **kw):
    scripts = list(script_per_proc)
    FakeProc.started = []

    def factory(argv, env, cwd):
        return FakeProc(argv, env, cwd, scripts.pop(0) if scripts else [])

    return ClaudeCliProvider("haiku", claude_bin="/usr/bin/true", process_factory=factory, env={}, **kw)


async def collect(p, msgs, images=()):
    return "".join([d async for d in p.stream(msgs, images=images)])


MSGS = [Message("system", "SYS"), Message("user", "open Safari")]


def test_spec_resolves_to_the_cli_provider_without_a_key():
    p = get_provider("claude-cli:haiku")
    assert isinstance(p, ClaudeCliProvider) and p.name == "claude-cli:haiku"
    assert get_provider("claude-code:").name == "claude-cli:default"
    # The API-key provider keeps its old spelling.
    assert type(get_provider("claude:claude-haiku-5-5")).__name__ != "ClaudeCliProvider"


def test_streams_text_deltas_and_records_usage():
    p = provider([events(["click 1", "0 20\n", 'done "ok"\n'])], keep_spare=False)
    out = asyncio.run(collect(p, MSGS))
    assert out == 'click 10 20\ndone "ok"\n'
    assert p.timing.input_tokens == 9 and p.timing.first_token_at is not None


def test_argv_is_locked_down():
    argv = launch_argv("/x/claude", "haiku", "low", "SYS")
    joined = " ".join(argv)
    for flag in ("-p", "--tools", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert json.loads(argv[argv.index("--mcp-config") + 1]) == {"mcpServers": {}}
    assert "--effort low" in joined and "--model haiku" in joined
    assert "--dangerously-skip-permissions" not in joined


def test_child_env_never_carries_an_api_key():
    env = {"HOME": "/h", "ANTHROPIC_API_KEY": "sk-ant-x", "ANTHROPIC_AUTH_TOKEN": "t", "OPENAI_API_KEY": "o"}
    env["CLAUDE_CONFIG_DIR"] = "/h/.claude-work"
    out = child_env("/usr/bin/true", env)
    assert "ANTHROPIC_API_KEY" not in out and "ANTHROPIC_AUTH_TOKEN" not in out and "OPENAI_API_KEY" not in out
    assert out["CLAUDE_CONFIG_DIR"] == "/h/.claude-work"


def test_images_go_inline_as_base64():
    f = Frame(b"\xff\xd8jpeg", 10, 10, 0.0)
    system, msg = user_message(MSGS, [f])
    assert system == "SYS"
    block = msg["message"]["content"][0]
    assert block["type"] == "image" and base64.b64decode(block["source"]["data"]) == b"\xff\xd8jpeg"
    assert msg["message"]["content"][-1] == {"type": "text", "text": "open Safari"}


def test_an_error_result_raises():
    p = provider([events([], error=True)], keep_spare=False)
    with pytest.raises(ProviderError, match="reported an error"):
        asyncio.run(collect(p, MSGS))


def test_a_spare_process_hides_the_cold_start_on_the_next_turn():
    p = provider([events(["done\n"]), events(["done\n"]), events(["done\n"])])

    async def go():
        await collect(p, MSGS)
        await collect(p, MSGS)
        await p.close()

    asyncio.run(go())
    # First turn starts cold; the second uses the spare started during the first.
    assert p.cold_starts == 1
    assert len(FakeProc.started) >= 2  # turn 1 cold, then the spare turn 2 used


def test_a_changed_system_prompt_does_not_reuse_the_spare():
    p = provider([events(["a\n"]), events(["b\n"]), events(["c\n"])])

    async def go():
        await collect(p, MSGS)
        await collect(p, [Message("system", "OTHER"), Message("user", "x")])
        await p.close()

    asyncio.run(go())
    assert p.cold_starts == 2


def test_no_trusted_cli_names_the_fix():
    p = ClaudeCliProvider("haiku", claude_bin=None, env={})
    with pytest.raises(ProviderError, match="claude"):
        asyncio.run(collect(p, MSGS))


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="posix")
def test_a_real_child_process_speaks_stream_json(tmp_path):
    # A stub executable stands in for the CLI: it echoes one recorded reply.
    stub = tmp_path / "claude"
    reply = "\n".join(json.dumps(e) for e in events(["press tab\n"]))
    stub.write_text(f"#!/bin/sh\ncat > /dev/null\ncat <<'EOF'\n{reply}\nEOF\n", encoding="utf-8")
    stub.chmod(0o755)
    p = ClaudeCliProvider("haiku", claude_bin=str(stub), env={"PATH": "/usr/bin:/bin"}, keep_spare=False)
    assert asyncio.run(collect(p, MSGS)) == "press tab\n"


def test_a_spec_can_name_its_effort():
    p = get_provider("claude-cli:sonnet@medium")
    assert p.model == "sonnet" and p.effort == "medium" and p.name == "claude-cli:sonnet"
    assert get_provider("claude-cli:haiku").effort == "low"
    with pytest.raises(ProviderError):
        get_provider("claude-cli:haiku@turbo")


def test_the_recommended_fast_decider_has_a_stronger_fallback():
    from freefall.decide import get_decider
    from freefall.decide.fast import RECOMMENDED

    d = get_decider(RECOMMENDED)
    assert d.primary.provider.name == "claude-cli:haiku" and d.primary.provider.effort == "low"
    assert d.fallback.provider.name == "claude-cli:sonnet" and d.fallback.provider.effort == "medium"
