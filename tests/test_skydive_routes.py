"""Fork: Anthropic API on the plan credit, then the ChatGPT plan, with quiet fallback on billing or usage
limits (providers/routes.py), and the Anthropic request shape. Fake transports only: no network."""

import asyncio

import pytest

from freefall.config import Config
from freefall.providers import anthropic as anth
from freefall.providers import get_provider
from freefall.providers.base import Message, ProviderError
from freefall.providers.routes import REST_S, RestBook, RouteChain, limit_refusal

MSGS = [Message("system", "SYS"), Message("user", "open Calculator")]


class Stub:
    supports_images = True

    def __init__(self, name, reply="done\n", error=None):
        self.name, self.reply, self.error, self.calls = name, reply, error, 0

    async def stream(self, messages, **kw):
        self.calls += 1
        if self.error:
            raise self.error
        yield self.reply


def run(chain):
    async def go():
        return "".join([d async for d in chain.stream(MSGS)])

    return asyncio.run(go())


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.mark.parametrize(
    "error",
    [
        ProviderError("HTTP 402 from api.anthropic.com: payment required (billing_error)", status=402),
        ProviderError("HTTP 400 from api.anthropic.com: Your credit balance is too low to access the Anthropic API.", status=400),
        ProviderError("Anthropic error: billing_error"),
        ProviderError("Codex turn failed: You've hit your usage limit. Upgrade to Pro or try again later."),
    ],
)
def test_billing_or_limit_moves_on_quietly_and_rests_six_hours(error, tmp_path):
    clock = Clock()
    first, second = Stub("anthropic:claude-haiku-5-5", error=error), Stub("chatgpt:default", "click 1 1\n")
    lines = []
    chain = RouteChain([first, second], RestBook(tmp_path / "rest.json", clock), lines.append)
    assert run(chain) == "click 1 1\n"
    assert len(lines) == 1 and "6 hours" in lines[0]
    assert run(chain) == "click 1 1\n" and first.calls == 1  # resting: not asked again
    first.error = None
    clock.t += REST_S + 1
    assert run(chain) == "done\n" and first.calls == 2  # tried again after 6 hours
    assert (tmp_path / "rest.json").stat().st_mode & 0o777 == 0o600


def test_a_blip_is_not_a_limit_and_is_raised():
    blip = ProviderError("HTTP 503 from api.anthropic.com: overloaded", status=503)
    assert not limit_refusal(blip)
    chain = RouteChain([Stub("a", error=blip), Stub("b")], RestBook(None))
    with pytest.raises(ProviderError, match="503"):
        run(chain)


def test_every_route_limited_is_an_error_never_another_paid_route():
    e = ProviderError("credit balance is too low", status=400)
    chain = RouteChain([Stub("a", error=e), Stub("b", error=ProviderError("usage limit reached"))], RestBook(None))
    with pytest.raises(ProviderError, match="every model route"):
        run(chain)


def test_spec_builds_the_users_order_without_keys():
    cfg = Config(route_order=["anthropic:claude-haiku-5-5@low", "chatgpt:"])
    chain = get_provider("routes:", cfg)
    assert [r.name for r in chain.routes] == ["anthropic:claude-haiku-5-5", "chatgpt:default"]


def test_anthropic_request_caches_the_system_prompt_and_is_tagged(monkeypatch):
    seen = {}

    async def fake_sse(url, *, headers, payload, **kw):
        seen.update(url=url, headers=headers, payload=payload)
        yield {"type": "message_start", "message": {"usage": {"input_tokens": 5}}}
        yield {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "done\n"}}
        yield {"type": "message_stop"}

    monkeypatch.setattr(anth, "sse_json", fake_sse)
    p = anth.AnthropicProvider("claude-haiku-5-5", "k", "https://api.anthropic.com/v1", effort="low")
    out = asyncio.run(_collect(p))
    assert out == "done\n"
    body = seen["payload"]
    assert body["system"] == [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}]
    assert body["metadata"] == {"user_id": "freefall"}
    assert body["output_config"] == {"effort": "low"}
    assert "thinking" not in body and seen["url"] == "https://api.anthropic.com/v1/messages"


def test_anthropic_effort_from_the_spec():
    p = get_provider("anthropic:claude-sonnet-5-5@medium", Config())
    assert p.model == "claude-sonnet-5-5" and p.effort == "medium" and p.name == "anthropic:claude-sonnet-5-5"


def test_a_billing_error_event_in_the_stream_reads_as_a_limit(monkeypatch):
    async def fake_sse(url, **kw):
        yield {"type": "error", "error": {"type": "billing_error"}}

    monkeypatch.setattr(anth, "sse_json", fake_sse)
    p = anth.AnthropicProvider("claude-haiku-5-5", "k", "https://api.anthropic.com/v1")
    with pytest.raises(ProviderError) as e:
        asyncio.run(_collect(p))
    assert limit_refusal(e.value)


async def _collect(p):
    return "".join([d async for d in p.stream(MSGS)])


def test_the_apps_pick_leads_the_chain():
    cfg = Config(route_order=["anthropic:claude-haiku-5-5@low", "chatgpt:"])
    assert [r.name for r in get_provider("anthropic:claude-haiku-5-5", cfg).routes] == ["anthropic:claude-haiku-5-5", "chatgpt:default"]
    assert [r.name for r in get_provider("chatgpt:", cfg).routes] == ["chatgpt:default", "anthropic:claude-haiku-5-5"]
    assert get_provider("openrouter:x/y", cfg).name == "openrouter:x/y"  # not listed: unchanged
    assert get_provider("anthropic:claude-haiku-5-5", Config()).name == "anthropic:claude-haiku-5-5"


def test_the_app_brain_starts_with_carloss_defaults(monkeypatch, tmp_path):
    import sys

    from freefall import config as c

    monkeypatch.setattr(c, "CONFIG_PATHS", [tmp_path / "none.toml"])
    assert c.load_config().approval == "app"  # a checkout: upstream defaults
    monkeypatch.setattr(sys, "executable", "/Applications/Freefall.app/Contents/Resources/brain/python/bin/python3")
    cfg = c.load_config()
    assert cfg.provider == "anthropic:claude-sonnet-5-5@low" and cfg.route_order[1] == "chatgpt:" and cfg.approval == "app"
    assert cfg.drive_allowed is True and cfg.decider == "local"  # carlos/drive-10x: no model safety check
    (tmp_path / "user.toml").write_text('approval = "app"\n')
    monkeypatch.setattr(c, "CONFIG_PATHS", [tmp_path / "user.toml"])
    assert c.load_config().approval == "app"  # a config file still wins


def test_the_fast_check_is_haiku_on_the_credit_with_no_route_chain():
    from freefall.config import FORK_DECIDER
    from freefall.decide import get_decider

    cfg = Config(route_order=["anthropic:claude-haiku-5-5@low", "chatgpt:"])
    d = get_decider(FORK_DECIDER, cfg)
    assert d.primary.provider.name == "anthropic:claude-haiku-5-5" and d.fallback is None


@pytest.mark.parametrize("error", [ProviderError("no Anthropic API key (set ANTHROPIC_API_KEY)"), ProviderError("HTTP 401 from api.anthropic.com: invalid x-api-key", status=401)])
def test_a_route_without_a_usable_key_is_skipped_but_not_rested(error):
    first, second = Stub("anthropic:claude-haiku-5-5", error=error), Stub("chatgpt:default", "ok\n")
    book = RestBook(None)
    chain = RouteChain([first, second], book)
    assert run(chain) == "ok\n" and not book.resting(first.name)
    first.error = None
    assert run(chain) == "done\n"  # used again as soon as the key is there


def test_the_last_route_without_a_key_still_reports_it():
    chain = RouteChain([Stub("a", error=ProviderError("no Anthropic API key"))], RestBook(None))
    with pytest.raises(ProviderError, match="no Anthropic API key"):
        run(chain)


def test_the_app_brain_writes_run_logs_to_an_absolute_folder(monkeypatch, tmp_path):
    import sys
    from pathlib import Path

    from freefall import config as c

    (tmp_path / "user.toml").write_text('log_sessions = true\nruns_dir = "runs"\n')
    monkeypatch.setattr(c, "CONFIG_PATHS", [tmp_path / "user.toml"])
    monkeypatch.setattr(sys, "executable", "/Applications/Freefall.app/Contents/Resources/brain/python/bin/python3")
    assert Path(c.load_config().runs_dir).is_absolute()
