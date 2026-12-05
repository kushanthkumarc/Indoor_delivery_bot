"""Runtime for LAN-linked rovers: client registry, latest-status cache and the background poller.

The poller registers each reachable rover with the existing RobotStatusService as a 'gateway connection',
so freshness (ONLINE / STALE / OFFLINE), dashboard events and the heartbeat monitor behave exactly as they do
for a robot that connects over /ws/robot."""
import asyncio
import logging
import time

from sqlalchemy import select

from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.rover.client import RoverClient, RoverError, RoverUnavailable
from app.rover.models import RoverLink
from app.rover.telemetry import normalize

logger = logging.getLogger(__name__)
_TRANSPORT_ID = "esp32-lan"
_OFFLINE_AFTER_FAILURES = 3


class RoverRuntime:
    def __init__(self) -> None:
        self._clients: dict[str, RoverClient] = {}
        self._latest: dict[str, tuple[dict, float]] = {}
        self._failures: dict[str, int] = {}
        self._connected: set[str] = set()
        self._task: asyncio.Task | None = None

    # ---- clients ---------------------------------------------------------------------------------
    def client_for(self, robot_id: str, base_url: str) -> RoverClient:
        c = self._clients.get(robot_id)
        if c is None or c.base_url != base_url:
            c = RoverClient(base_url, user=settings.ROVER_ESP32_USER, password=settings.ROVER_ESP32_PASSWORD,
                            timeout=settings.ROVER_REQUEST_TIMEOUT_S)
            self._clients[robot_id] = c
        return c

    async def forget(self, robot_id: str) -> None:
        c = self._clients.pop(robot_id, None)
        if c:
            await c.close()
        self._latest.pop(robot_id, None)
        self._failures.pop(robot_id, None)
        if robot_id in self._connected:
            self._connected.discard(robot_id)
            from app.dashboard.service import status_service
            await status_service.gateway_disconnected(robot_id, _TRANSPORT_ID)

    # ---- cache -----------------------------------------------------------------------------------
    def remember(self, robot_id: str, raw: dict) -> None:
        self._latest[robot_id] = (raw, time.monotonic())

    def latest(self, robot_id: str) -> tuple[dict, float] | None:
        """(raw status, age in seconds) or None."""
        hit = self._latest.get(robot_id)
        return (hit[0], time.monotonic() - hit[1]) if hit else None

    # ---- poller ----------------------------------------------------------------------------------
    async def _poll_one(self, link: RoverLink) -> None:
        from app.dashboard.service import status_service
        rid = str(link.robot_id)
        try:
            raw = await self.client_for(rid, link.base_url).status()
        except RoverError:
            n = self._failures[rid] = self._failures.get(rid, 0) + 1
            if n >= _OFFLINE_AFTER_FAILURES and rid in self._connected:
                self._connected.discard(rid)
                await status_service.gateway_disconnected(rid, _TRANSPORT_ID)
            return
        self._failures[rid] = 0
        self.remember(rid, raw)
        if rid not in self._connected:
            if not await status_service.gateway_connected(rid, _TRANSPORT_ID):
                return                       # a real /ws/robot gateway owns this robot; do not compete
            self._connected.add(rid)
        payload = normalize(raw)
        try:
            await status_service.update_gateway_telemetry(rid, payload)
        except Exception:
            logger.exception("rover telemetry update failed for robot %s", rid)

    async def _loop(self) -> None:
        while True:
            try:
                async with AsyncSessionLocal() as db:
                    links = (await db.execute(select(RoverLink))).scalars().all()
                await asyncio.gather(*(self._poll_one(link) for link in links))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("rover poller iteration failed")
            await asyncio.sleep(max(0.25, settings.ROVER_POLL_INTERVAL_S))

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="rover_poller")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for c in self._clients.values():
            await c.close()
        self._clients.clear()


rover_runtime = RoverRuntime()
