"""Translate the ESP32 ``/api/status`` payload into backend semantics."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from app.db.models import ControlMode, RobotStatus, SafetyState, SlamState

# Firmware state names (STN[]) that mean the rover is moving on its own.
_AUTONOMOUS_STATES = {
    "PLAYING",
    "REPLAY",
    "DELIVERY",
    "VERIFIED",
    "RETURN",
    "RETURNING",
    "AUTO",
    "AVOIDING",
    "WAITING",
}
_MANUAL_STATES = {"IDLE", "MANUAL", "RECORDING", "REC", "PAUSED", "HOME"}


def control_mode_from_status(payload: dict[str, Any]) -> ControlMode:
    state = str(payload.get("state") or payload.get("raw") or "").upper()
    if state in {"E-STOP", "ESTOP", "ST_ESTOP"}:
        return ControlMode.STOPPED
    if state in _AUTONOMOUS_STATES:
        return ControlMode.AUTONOMOUS
    if state in _MANUAL_STATES:
        return ControlMode.MANUAL
    return ControlMode.MANUAL


def safety_state_from_status(payload: dict[str, Any]) -> SafetyState:
    state = str(payload.get("state") or payload.get("raw") or "").upper()
    if state in {"E-STOP", "ESTOP", "ST_ESTOP"}:
        return SafetyState.EMERGENCY_STOP
    try:
        front = float(payload.get("f") or 0)
        threshold = float(payload.get("th") or 0)
    except (TypeError, ValueError):
        front, threshold = 0.0, 0.0
    if threshold and front and front < threshold:
        return SafetyState.SLOW
    if payload.get("blk") is True:
        return SafetyState.REPLAN
    return SafetyState.SAFE


def slam_state_from_status(payload: dict[str, Any]) -> SlamState:
    """There is no SLAM. TRACKING only means a QR room checkpoint was seen."""
    q = payload.get("q") or {}
    try:
        room = int(q.get("room", -1))
    except (TypeError, ValueError):
        room = -1
    return SlamState.TRACKING if room >= 0 else SlamState.IDLE


def pose_from_status(payload: dict[str, Any]) -> tuple[float, float, float]:
    """Firmware reports centimetres and degrees; backend stores metres/radians."""
    try:
        x = float(payload.get("x") or 0.0) / 100.0
        y = float(payload.get("y") or 0.0) / 100.0
        theta = math.radians(float(payload.get("h") or 0.0))
    except (TypeError, ValueError):
        return 0.0, 0.0, 0.0
    return x, y, theta


def connection_state(last_seen: datetime | None, timeout_s: int) -> str:
    if last_seen is None:
        return "UNKNOWN"
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - last_seen).total_seconds()
    if age <= timeout_s:
        return "ONLINE"
    if age <= timeout_s * 6:
        return "STALE"
    return "OFFLINE"


def route_list(payload: dict[str, Any]) -> list[dict[str, Any]]:
    dests = payload.get("dests")
    return dests if isinstance(dests, list) else []


def delivery_block(payload: dict[str, Any]) -> dict[str, Any]:
    block = payload.get("d")
    return block if isinstance(block, dict) else {}


def is_rover_online(status: RobotStatus) -> bool:
    return status == RobotStatus.ONLINE
