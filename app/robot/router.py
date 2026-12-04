"""Rover console API — the endpoints the 3D operator console needs.

The console is the dashboard that the ESP32 serves on its own hotspot,
rewired to talk to this backend instead of the ESP32.  The backend is the only
component that speaks the firmware API, so the console never talks to the
rover directly.

Everything here fails soft: a rover that is switched off produces a clean
503, never a crashed request.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_admin
from app.core.config import settings
from app.db.models import Robot, User
from app.db.session import get_db
from app.robot.client import Esp32Client, RobotUnavailable
from app.robot.routes import build_route_payload

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/robot", tags=["Rover Console"])

_require_admin = Depends(require_admin())


class DriveRequest(BaseModel):
    direction: str = Field(
        ...,
        description="F forward, B backward, L left, R right, S stop",
        pattern="^[FBLRS]$",
    )


class SpeedRequest(BaseModel):
    value: int = Field(..., ge=100, le=255)


def _client_for(robot: Robot) -> Esp32Client:
    return Esp32Client(
        base_url=robot.base_url or settings.ROBOT_BASE_URL,
        api_user=robot.api_user,
        api_password=robot.api_password,
    )


async def _first_robot(db: AsyncSession) -> Robot | None:
    result = await db.execute(
        select(Robot).order_by(Robot.created_at.asc()).limit(1)
    )
    return result.scalars().first()


@router.get("/telemetry")
async def get_rover_telemetry(
    db: Annotated[AsyncSession, Depends(get_db)],
    _admin: User = _require_admin,
) -> dict[str, Any]:
    """The raw report the rover sent last, exactly as the firmware sent it.

    The console draws its 3D scene from this payload, so it must stay the
    firmware's own JSON and not a re-interpretation of it.
    """
    robot = await _first_robot(db)
    if robot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "ROBOT_NOT_FOUND"},
        )

    payload = robot.telemetry_json if isinstance(robot.telemetry_json, dict) else {}
    client = _client_for(robot)
    try:
        live = await client.status()
        payload = live or payload
    except RobotUnavailable as exc:
        # The stored report is still useful; the console marks it as stale.
        logger.info("Rover unreachable for the console: %s", exc)

    return {
        "robot_id": str(robot.id),
        "name": robot.name,
        "connection_state": "ONLINE" if payload else "UNKNOWN",
        "reported_at": robot.last_seen.isoformat() if robot.last_seen else None,
        "status": payload,
    }


@router.get("/routes")
async def get_rover_routes(
    db: Annotated[AsyncSession, Depends(get_db)],
    _admin: User = _require_admin,
) -> dict[str, Any]:
    """Saved routes with their polylines, used to draw the floor plan."""
    robot = await _first_robot(db)
    if robot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "ROBOT_NOT_FOUND"},
        )
    client = _client_for(robot)
    try:
        return await build_route_payload(robot, client)
    except RobotUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "ROBOT_UNREACHABLE", "message": str(exc)},
        ) from exc


@router.post("/drive")
async def drive_rover(
    body: DriveRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _admin: User = _require_admin,
) -> dict[str, Any]:
    """Manual drive, the same command the rover's own dashboard sends."""
    robot = await _first_robot(db)
    if robot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "ROBOT_NOT_FOUND"},
        )
    client = _client_for(robot)
    try:
        result = await client.drive(body.direction)
    except RobotUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "ROBOT_UNREACHABLE", "message": str(exc)},
        ) from exc
    return {"ok": True, "direction": body.direction, "result": result}


@router.post("/speed")
async def set_rover_speed(
    body: SpeedRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _admin: User = _require_admin,
) -> dict[str, Any]:
    """Set the rover's motor speed (100-255)."""
    robot = await _first_robot(db)
    if robot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "ROBOT_NOT_FOUND"},
        )
    client = _client_for(robot)
    try:
        result = await client.speed(body.value)
    except RobotUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "ROBOT_UNREACHABLE", "message": str(exc)},
        ) from exc
    return {"ok": True, "speed": body.value, "result": result}
