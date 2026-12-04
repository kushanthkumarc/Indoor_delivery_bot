"""The addresses this backend can be reached on.

The operator moves between networks during a demo - the rover's access point,
the phone's hotspot, a cable - so the app asks the backend which addresses it
has instead of asking anybody to type an address blind.
"""

from __future__ import annotations

import socket
from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(tags=["network"])


def _local_ipv4_addresses() -> list[str]:
    """Every IPv4 address of this machine, without sending any traffic."""
    addresses: list[str] = []

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = info[4][0]
            if address and address not in addresses:
                addresses.append(address)
    except socket.gaierror:
        pass

    # The address the machine uses to reach the outside world.
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.1", 9))  # reserved, never routed
            address = probe.getsockname()[0]
            if address and address not in addresses:
                addresses.append(address)
        finally:
            probe.close()
    except OSError:
        pass

    return addresses


@router.get("/network")
async def get_network_info(request: Request) -> dict[str, Any]:
    """The URLs this backend answers on, plus the rover's address."""
    scheme = request.url.scheme
    port = request.url.port or (443 if scheme == "https" else 80)

    urls: list[str] = []
    for address in _local_ipv4_addresses():
        url = f"{scheme}://{address}:{port}"
        if url not in urls:
            urls.append(url)

    # The loopback address, useful over a USB cable.
    loopback_url = f"{scheme}://127.0.0.1:{port}"
    if loopback_url not in urls:
        urls.append(loopback_url)

    console = urls[0] + "/console/console.html" if urls else None
    return {
        "urls": urls,
        "console": console,
        "rover_hint": "http://192.168.4.1",
    }
