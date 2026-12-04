"""Short-lived single-use WebSocket tickets.

The Android app never puts its JWT in a WebSocket URL.  It exchanges the JWT
for a 60-second ticket over HTTPS and connects to
``/ws/dashboard?ticket=<ticket>``.

Tickets are signed JWTs.  Single-use is enforced in-process, which is
sufficient for the single-laptop demo deployment; a multi-process deployment
would move the used-ticket set to Redis.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import uuid4

import jwt
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth.dependencies import require_role
from app.core.config import settings
from app.db.models import User, UserRole

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

TICKET_TTL_S = 60
_TICKET_TYPE = "ws"

# jti -> expiry epoch seconds
_used_tickets: dict[str, float] = {}


class WebSocketTicketResponse(BaseModel):
    ticket: str
    expires_in: int = TICKET_TTL_S


def _prune_used() -> None:
    now = time.time()
    for jti, expiry in list(_used_tickets.items()):
        if expiry <= now:
            _used_tickets.pop(jti, None)


def create_ws_ticket(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "role": user.role.value,
        "type": _TICKET_TYPE,
        "jti": str(uuid4()),
        "iat": now,
        "exp": now + timedelta(seconds=TICKET_TTL_S),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def consume_ws_ticket(ticket: str) -> dict | None:
    """Validate and burn a ticket. Returns the payload or None."""
    _prune_used()
    try:
        payload = jwt.decode(
            ticket, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM]
        )
    except jwt.InvalidTokenError:
        return None

    if payload.get("type") != _TICKET_TYPE:
        return None

    jti = payload.get("jti")
    if not jti or jti in _used_tickets:
        return None

    _used_tickets[jti] = float(payload.get("exp") or time.time() + TICKET_TTL_S)
    return payload


@router.post("/ws-ticket", response_model=WebSocketTicketResponse)
async def issue_ws_ticket(
    user: Annotated[User, Depends(require_role(UserRole.ADMIN))],
) -> WebSocketTicketResponse:
    return WebSocketTicketResponse(ticket=create_ws_ticket(user), expires_in=TICKET_TTL_S)
