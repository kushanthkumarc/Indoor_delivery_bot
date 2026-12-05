"""Console API for a robot's SMART-MATE ESP32, reached over the LAN.

Read access (status, routes, map, robot list): ADMIN, or a USER who has been granted the robot.
Control (drive, speed, every action) and the camera frame: ADMIN only. Receiver code material (token / OTP)
is returned to administrators only. `confirm` is not exposed: it completes a delivery and may only follow
recipient verification, never an operator click."""
import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user, require_admin
from app.db.models import EventSeverity, Robot, User, UserRobotAccess, UserRole
from app.db.session import get_db
from app.events.service import log_event
from app.rover.client import PASSTHROUGH_CODES, RoverClient, RoverUnavailable, validate_base_url
from app.rover.models import RoverLink
from app.rover.service import rover_runtime
from app.rover.telemetry import OPERATOR_ACTIONS, normalize, redact_for_viewer

router = APIRouter(prefix="/rover", tags=["rover"])
DB = Annotated[AsyncSession, Depends(get_db)]
Admin = Annotated[User, Depends(require_admin())]
Viewer = Annotated[User, Depends(get_current_user)]

NAME_RE = re.compile(r"^[A-Za-z0-9 _-]{0,14}$")     # mirrors the firmware's cleanName()
REF_RE = re.compile(r"^[A-Za-z0-9-]{0,36}$")        # mirrors the firmware's cleanRef()
FRESH_S, STALE_S = 3.0, 5.0
NEEDS_SLOT = {"select", "delete"}


def _err(code: int, error: str) -> HTTPException:
    return HTTPException(status_code=code, detail={"error": error})


def _state(age: float | None) -> str:
    if age is None or age > STALE_S:
        return "OFFLINE"
    return "ONLINE" if age <= FRESH_S else "STALE"


# ---------------------------------------------------------------------------------------------------
# dependencies (small functions so tests can override them)
# ---------------------------------------------------------------------------------------------------
async def _link(db: AsyncSession, robot_id: str) -> RoverLink:
    link = await db.get(RoverLink, robot_id)
    if link is None:
        raise _err(404, "ROVER_NOT_LINKED")
    return link


async def _can_view(db: AsyncSession, user: User, robot_id: str) -> bool:
    if user.role == UserRole.ADMIN:
        return True
    res = await db.execute(select(UserRobotAccess).where(
        UserRobotAccess.user_id == str(user.id), UserRobotAccess.robot_id == robot_id))
    return res.scalar_one_or_none() is not None


async def viewer_client(robot_id: str, db: DB, user: Viewer) -> tuple[RoverClient, bool]:
    if not await _can_view(db, user, robot_id):
        raise _err(403, "ROBOT_ACCESS_DENIED")
    link = await _link(db, robot_id)
    return rover_runtime.client_for(robot_id, link.base_url), user.role == UserRole.ADMIN


async def admin_client(robot_id: str, db: DB, user: Admin) -> RoverClient:
    link = await _link(db, robot_id)
    return rover_runtime.client_for(robot_id, link.base_url)


ViewerClient = Annotated[tuple[RoverClient, bool], Depends(viewer_client)]
AdminClient = Annotated[RoverClient, Depends(admin_client)]


def _upstream(code: int, body: dict) -> Response:
    import json
    return Response(json.dumps(body), status_code=code if code in PASSTHROUGH_CODES else 502,
                    media_type="application/json")


async def _guard(awaitable):
    try:
        return await awaitable
    except RoverUnavailable:
        raise _err(503, "ROVER_UNREACHABLE") from None


# ---------------------------------------------------------------------------------------------------
# link management (ADMIN)
# ---------------------------------------------------------------------------------------------------
class LinkBody(BaseModel):
    base_url: str = Field(max_length=255)


@router.put("/robots/{robot_id}/link")
async def set_link(robot_id: str, body: LinkBody, db: DB, admin: Admin) -> dict:
    if await db.get(Robot, robot_id) is None:
        raise _err(404, "ROBOT_NOT_FOUND")
    try:
        url = validate_base_url(body.base_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"error": "INVALID_ROVER_URL", "message": str(exc)}) from None
    link = await db.get(RoverLink, robot_id)
    if link is None:
        db.add(RoverLink(robot_id=robot_id, base_url=url))
    else:
        link.base_url = url
    await log_event(db, type="rover.link_set", robot_id=robot_id, user_id=str(admin.id), payload={"base_url": url})
    await db.commit()                          # visible to the very next request, not after the response is sent
    await rover_runtime.forget(robot_id)       # new address -> fresh client and connection state
    return {"robot_id": robot_id, "base_url": url}


@router.get("/robots/{robot_id}/link")
async def get_link(robot_id: str, db: DB, admin: Admin) -> dict:
    link = await _link(db, robot_id)
    return {"robot_id": robot_id, "base_url": link.base_url}


@router.delete("/robots/{robot_id}/link", status_code=204, response_class=Response)
async def delete_link(robot_id: str, db: DB, admin: Admin) -> Response:
    link = await _link(db, robot_id)
    await db.delete(link)
    await log_event(db, type="rover.link_removed", robot_id=robot_id, user_id=str(admin.id), payload={})
    await db.commit()
    await rover_runtime.forget(robot_id)
    return Response(status_code=204)


# ---------------------------------------------------------------------------------------------------
# read (ADMIN or granted USER)
# ---------------------------------------------------------------------------------------------------
@router.get("/robots")
async def my_rovers(db: DB, user: Viewer) -> list[dict]:
    links = (await db.execute(select(RoverLink))).scalars().all()
    out = []
    for link in links:
        rid = str(link.robot_id)
        if not await _can_view(db, user, rid):
            continue
        robot = await db.get(Robot, rid)
        hit = rover_runtime.latest(rid)
        out.append({"robot_id": rid, "name": robot.name if robot else rid,
                    "link_state": _state(hit[1] if hit else None)})
    return out


@router.get("/{robot_id}/status")
async def status(robot_id: str, ctx: ViewerClient) -> dict:
    client, is_admin = ctx
    hit = rover_runtime.latest(robot_id)
    stale = False
    if hit and hit[1] < 2.0:
        raw, age = hit
    else:
        try:
            raw = await client.status()
            rover_runtime.remember(robot_id, raw)
            age = 0.0
        except RoverUnavailable:
            if not hit:
                raise _err(503, "ROVER_UNREACHABLE") from None
            raw, age, stale = hit[0], hit[1], True
    return {"link": {"state": _state(age), "age_s": round(age, 1), "stale": stale},
            "firmware": redact_for_viewer(raw, is_admin=is_admin),
            "normalized": normalize(raw)}


@router.get("/{robot_id}/info")
async def info(robot_id: str, ctx: ViewerClient) -> dict:
    return await _guard(ctx[0].info())


@router.get("/{robot_id}/routes/{slot}/map")
async def route_map(robot_id: str, slot: int, ctx: ViewerClient) -> Response:
    if not 0 <= slot <= 4:
        raise _err(422, "INVALID_SLOT")
    code, body = await _guard(ctx[0].route_map(slot))
    return _upstream(code, body)


# ---------------------------------------------------------------------------------------------------
# control (ADMIN)
# ---------------------------------------------------------------------------------------------------
class DriveBody(BaseModel):
    d: Literal["F", "B", "L", "R", "S"]


class SpeedBody(BaseModel):
    v: int = Field(ge=100, le=255)


class ActionBody(BaseModel):
    i: int | None = Field(default=None, ge=0, le=4)
    dest: str | None = Field(default=None, max_length=14)
    ref: str | None = Field(default=None, max_length=36)

    @field_validator("dest")
    @classmethod
    def _dest(cls, v):
        if v is not None and not NAME_RE.match(v):
            raise ValueError("route name: letters, digits, space, - and _ only (max 14)")
        return v

    @field_validator("ref")
    @classmethod
    def _ref(cls, v):
        if v is not None and not REF_RE.match(v):
            raise ValueError("reference: letters, digits and - only (max 36)")
        return v


@router.post("/{robot_id}/drive")
async def drive(robot_id: str, body: DriveBody, client: AdminClient) -> Response:
    """Hold-to-drive: the firmware stops the motors 450 ms after the last command, so a dropped link stops it."""
    return _upstream(*await _guard(client.drive(body.d)))


@router.post("/{robot_id}/speed")
async def speed(robot_id: str, body: SpeedBody, client: AdminClient) -> Response:
    return _upstream(*await _guard(client.speed(body.v)))


@router.post("/{robot_id}/actions/{name}")
async def action(robot_id: str, name: str, body: ActionBody, db: DB, admin: Admin, client: AdminClient) -> Response:
    if name not in OPERATOR_ACTIONS:
        raise _err(404, "UNKNOWN_ACTION")
    params: dict[str, Any] = {}
    if name in NEEDS_SLOT:
        if body.i is None:
            raise _err(422, "SLOT_REQUIRED")
        params["i"] = body.i
    if name == "save" and body.dest:
        params["dest"] = body.dest
    if name == "delivery" and body.ref:
        params["ref"] = body.ref
    code, reply = await _guard(client.action(name, **params))
    await log_event(db, type=f"rover.{name}", robot_id=robot_id, user_id=str(admin.id),
                    severity=EventSeverity.WARN if name == "estop" else EventSeverity.INFO,
                    payload={"params": params, "ok": bool(reply.get("ok")), "http": code})
    return _upstream(code, reply)


@router.get("/{robot_id}/camera/frame.jpg")
async def camera_frame(robot_id: str, client: AdminClient) -> Response:
    frame = await _guard(client.phone_frame())
    if frame is None:
        raise _err(404, "NO_CAMERA_FRAME")
    return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
