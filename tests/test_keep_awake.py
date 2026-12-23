"""The keep-awake loop pings the address it is given and survives a failed ping."""
import asyncio

import httpx
import pytest

from app import main


async def test_keep_awake_pings_and_survives_errors(monkeypatch):
    seen = []

    class Client:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
        async def get(self, url):
            seen.append(url)
            if len(seen) == 1:
                raise httpx.ConnectError("down")
            if len(seen) == 3:
                raise asyncio.CancelledError
            return httpx.Response(200)

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    with pytest.raises(asyncio.CancelledError):
        await main.keep_awake("https://example.test/live", every_seconds=0)
    assert seen == ["https://example.test/live"] * 3
    # /live reports the pings, so a stopped loop can be seen from outside.
    assert main.PROCESS["keep_awake_pings"] >= 2 and main.PROCESS["last_ping"] == "200"
