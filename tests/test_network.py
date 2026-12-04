"""Network suggestions reflect the backend's actual HTTP/TLS scheme."""

import pytest
from starlette.requests import Request

import app.network as network


@pytest.mark.asyncio
async def test_network_urls_match_https_listener(monkeypatch):
    monkeypatch.setattr(network, "_local_ipv4_addresses", lambda: ["192.168.4.2"])
    request = Request(
        {
            "type": "http",
            "scheme": "https",
            "server": ("192.168.4.2", 8021),
            "client": ("192.168.4.1", 12345),
            "method": "GET",
            "path": "/network",
            "headers": [],
        }
    )

    result = await network.get_network_info(request)

    assert result["urls"] == [
        "https://192.168.4.2:8021",
        "https://127.0.0.1:8021",
    ]
    assert result["console"] == "https://192.168.4.2:8021/console/console.html"
    assert result["rover_hint"] == "http://192.168.4.1"
