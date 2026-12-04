"""Process-wide Nav2 bridge registry.

Nav2 transports need a live WebSocket, which is created once at startup.
The delivery router needs the same instance; this module is the meeting point
without importing the FastAPI application object.
"""

from __future__ import annotations

from app.nav2.bridge import Nav2Bridge

_bridge: Nav2Bridge | None = None


def set_nav2_bridge(bridge: Nav2Bridge | None) -> None:
    global _bridge
    _bridge = bridge


def get_nav2_bridge() -> Nav2Bridge | None:
    return _bridge
