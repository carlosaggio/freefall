"""Fork: the remote MCP link for Hermes on the Mac mini: loopback or this Mac's own tailnet address only,
behind the upstream bearer token. No network."""

import pytest

from freefall import mcp
from freefall.skydive import tailnet


def test_tailnet_ranges():
    assert tailnet.is_tailnet_ip("100.117.123.119") and tailnet.is_tailnet_ip("fd7a:115c:a1e0::1")
    for public in ("0.0.0.0", "192.168.1.5", "8.8.8.8", "100.128.0.1", "::", "example.com"):
        assert not tailnet.is_tailnet_ip(public), public


def test_http_off_without_the_switch(monkeypatch):
    monkeypatch.delenv("FREEFALL_MCP_ALLOW_HTTP", raising=False)
    with pytest.raises(ValueError, match="stdio"):
        mcp.run("100.117.123.119:8766")


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "8.8.8.8"])
def test_public_or_lan_addresses_are_refused(monkeypatch, host):
    monkeypatch.setenv("FREEFALL_MCP_ALLOW_HTTP", "1")
    with pytest.raises(ValueError, match="Tailscale"):
        mcp.run(f"{host}:8766")


def test_a_tailnet_address_of_another_device_is_refused(monkeypatch):
    monkeypatch.setenv("FREEFALL_MCP_ALLOW_HTTP", "1")
    monkeypatch.setattr(tailnet, "is_local", lambda host: False)
    with pytest.raises(ValueError, match="Tailscale"):
        mcp.run("100.117.123.119:8766")


def test_own_tailnet_address_starts_the_server(monkeypatch):
    from freefall.config import Config

    monkeypatch.setenv("FREEFALL_MCP_ALLOW_HTTP", "1")
    monkeypatch.setattr(tailnet, "is_local", lambda host: True)
    monkeypatch.setattr(mcp, "load_config", lambda: Config(mcp_allowed_sources=["100.75.127.16"]))
    started = {}

    def fake_run(coro):
        started["ok"] = True
        coro.close()

    monkeypatch.setattr(mcp.asyncio, "run", fake_run)
    mcp.run("100.117.123.119:8766")
    assert started == {"ok": True}


def test_the_server_refuses_a_short_token(monkeypatch):
    monkeypatch.setenv("FREEFALL_MCP_TOKEN", "short")
    with pytest.raises(ValueError, match="32"):
        mcp.build(host="100.117.123.119", port=8766, http=True).streamable_http_app()


# ---------------------------------------------------------------- source allow-list (before the token)
import asyncio  # noqa: E402

import httpx  # noqa: E402

TOKEN = "t" * 40


def _status(monkeypatch, peer, token=TOKEN, allowed=("100.75.127.16",)):
    monkeypatch.setenv("FREEFALL_MCP_TOKEN", TOKEN)
    app = mcp.build(host="100.117.123.119", port=8766, http=True, allowed_sources=list(allowed)).streamable_http_app()

    async def go():
        transport = httpx.ASGITransport(app=app, client=(peer, 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://100.117.123.119:8766") as c:
            r = await c.post("/mcp", headers={"Authorization": "Bearer " + token}, json={})
            return r.status_code

    return asyncio.run(go())


def test_an_unlisted_peer_is_refused_before_the_token_is_looked_at(monkeypatch):
    assert _status(monkeypatch, "100.64.0.9") == 403
    assert _status(monkeypatch, "100.64.0.9", token="wrong") == 403


def test_a_listed_peer_still_needs_the_token(monkeypatch):
    assert _status(monkeypatch, "100.75.127.16", token="wrong") == 401


def test_a_listed_peer_with_the_token_reaches_mcp(monkeypatch):
    # Past both checks the request reaches the MCP session manager, which is not started in this test.
    with pytest.raises(RuntimeError, match="Task group is not initialized"):
        _status(monkeypatch, "100.75.127.16")


def test_a_tailnet_bind_without_an_allow_list_is_refused(monkeypatch):
    from freefall.config import Config

    monkeypatch.setenv("FREEFALL_MCP_ALLOW_HTTP", "1")
    monkeypatch.setattr(tailnet, "is_local", lambda host: True)
    monkeypatch.setattr(mcp, "load_config", lambda: Config())
    with pytest.raises(ValueError, match="mcp_allowed_sources"):
        mcp.run("100.117.123.119:8766")


def test_resume_is_an_mcp_tool():
    names = {t.name for t in asyncio.run(mcp.build().list_tools())}
    assert "freefall_resume" in names
