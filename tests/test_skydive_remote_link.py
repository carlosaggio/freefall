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
    monkeypatch.setenv("FREEFALL_MCP_ALLOW_HTTP", "1")
    monkeypatch.setattr(tailnet, "is_local", lambda host: True)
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
