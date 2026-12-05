"""HTTP client for the SMART-MATE ESP32 firmware API (/api/status, /api/drive, /api/action, ...).

The firmware is a single-threaded web server, so calls to one rover are serialised through a small
semaphore and every response is size-capped."""
import asyncio
import ipaddress
from urllib.parse import urlparse

import httpx

MAX_JSON_BYTES = 64 * 1024
MAX_IMAGE_BYTES = 64 * 1024
PASSTHROUGH_CODES = {200, 403, 404, 409, 423}     # statuses the firmware uses for "refused"


class RoverError(Exception):
    pass


class RoverUnavailable(RoverError):
    """The ESP32 could not be reached (timeout, refused, bad answer)."""


def validate_base_url(url: str) -> str:
    """Return a normalised origin or raise ValueError. Only private/loopback/link-local IP literals and
    `.local` names are accepted, so an admin cannot point the backend at an arbitrary internet host."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must start with http:// or https://")
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError("URL must be just scheme://host[:port]")
    host = parsed.hostname or ""
    try:
        ip = ipaddress.ip_address(host)
        if not (ip.is_private or ip.is_loopback or ip.is_link_local) or ip.is_unspecified or ip.is_multicast:
            raise ValueError("rover address must be a private LAN address")
    except ValueError as exc:
        if "rover address" in str(exc):
            raise
        if not host.endswith(".local") or len(host) < 7:         # not an IP literal
            raise ValueError("use the rover's LAN IP address (or a .local name)") from None
    port = parsed.port
    return f"{parsed.scheme}://{host}" + (f":{port}" if port else "")


class RoverClient:
    def __init__(self, base_url: str, *, user: str = "", password: str = "", timeout: float = 3.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url
        auth = (user, password) if user else None
        self._http = httpx.AsyncClient(base_url=base_url, auth=auth, timeout=timeout, transport=transport,
                                       follow_redirects=False)
        self._gate = asyncio.Semaphore(2)

    async def _get(self, path: str, **params) -> httpx.Response:
        async with self._gate:
            try:
                return await self._http.get(path, params=params or None)
            except httpx.HTTPError as exc:
                raise RoverUnavailable(f"rover unreachable ({type(exc).__name__})") from None

    async def json(self, path: str, **params) -> tuple[int, dict]:
        r = await self._get(path, **params)
        if r.status_code == 401:
            raise RoverUnavailable("rover rejected the backend's login")
        if r.status_code not in PASSTHROUGH_CODES:
            raise RoverUnavailable(f"unexpected rover status {r.status_code}")
        if len(r.content) > MAX_JSON_BYTES:
            raise RoverUnavailable("rover reply too large")
        try:
            body = r.json()
        except ValueError:
            raise RoverUnavailable("rover reply is not JSON") from None
        if not isinstance(body, dict):
            raise RoverUnavailable("rover reply has an unexpected shape")
        return r.status_code, body

    async def status(self) -> dict:
        code, body = await self.json("/api/status")
        if code != 200:
            raise RoverUnavailable(f"status refused ({code})")
        return body

    async def info(self) -> dict:
        return (await self.json("/api/info"))[1]

    async def route_map(self, slot: int) -> tuple[int, dict]:
        return await self.json("/api/map", i=slot)

    async def drive(self, d: str) -> tuple[int, dict]:
        return await self.json("/api/drive", d=d)

    async def speed(self, v: int) -> tuple[int, dict]:
        return await self.json("/api/speed", v=v)

    async def action(self, name: str, **params) -> tuple[int, dict]:
        return await self.json("/api/action", name=name, **params)

    async def phone_frame(self) -> bytes | None:
        r = await self._get("/phoneframe.jpg")
        if r.status_code == 404 or not r.content:
            return None
        if r.status_code != 200 or len(r.content) > MAX_IMAGE_BYTES or not r.content.startswith(b"\xff\xd8"):
            raise RoverUnavailable("rover returned an invalid camera frame")
        return r.content

    async def close(self) -> None:
        await self._http.aclose()
