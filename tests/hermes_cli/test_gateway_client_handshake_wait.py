"""A slow local gateway gets a long handshake wait; a failure names its cause."""

import asyncio
from types import SimpleNamespace

import pytest
import websockets.asyncio.client as ws_client

from hermes_cli import gateway_client, gateway_runtime


@pytest.mark.parametrize("remote, expected", [("", 45), ("ws://example.invalid/api/ws", 10)])
def test_handshake_wait_and_cause(monkeypatch, remote, expected):
    seen = []

    def connect(url, **kwargs):
        seen.append(kwargs["open_timeout"])
        raise TimeoutError("timed out during opening handshake")

    monkeypatch.setenv("HERMES_TUI_GATEWAY_URL", remote)
    monkeypatch.setattr(ws_client, "connect", connect)
    monkeypatch.setattr(gateway_client, "connect", connect, raising=False)
    monkeypatch.setattr(gateway_runtime, "run_elsewhere_verdict", lambda home: None)
    monkeypatch.setattr(gateway_runtime, "attachable", lambda result: True)
    monkeypatch.setattr(gateway_runtime, "ensure_gateway_runtime",
                        lambda home, **kw: SimpleNamespace(state="ready", endpoint=object(), reason_code=None))
    monkeypatch.setattr(gateway_client, "_session_ticket", lambda *a, **kw: "ticket")
    monkeypatch.setattr(gateway_client, "gateway_ws_target", lambda endpoint, ticket: ("ws://127.0.0.1:1/api/ws", None))

    async def dial():
        async with gateway_client.connect_gateway():
            pass

    with pytest.raises(gateway_client.GatewayClientError, match=r"no local fallback \(TimeoutError\)"):
        asyncio.run(dial())
    assert seen == [expected]
