"""Keep backend destinations in sync with the routes saved on the rover."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Destination, Robot
from app.robot.mapping import route_list

logger = logging.getLogger(__name__)


def _looks_home(name: str) -> bool:
    lowered = (name or "").strip().lower()
    return lowered in {"home", "home base", "dock", "base", "charge", "charger"}


async def sync_routes(
    db: AsyncSession,
    robot: Robot,
    info: dict[str, Any] | None = None,
    status: dict[str, Any] | None = None,
    *,
    commit: bool = True,
) -> list[Destination]:
    """Upsert one ``Destination`` per route slot reported by the rover.

    Existing rows are matched on ``(robot_id, route_slot)``.  Rows that vanish
    from the rover are left in place: deliveries may still reference them and
    an operator can decide when to delete.
    """
    routes = route_list(info or {}) or route_list(status or {})
    if not routes:
        return []

    existing_result = await db.execute(
        select(Destination).where(Destination.robot_id == str(robot.id))
    )
    existing = {
        d.route_slot: d
        for d in existing_result.scalars().all()
        if d.route_slot is not None
    }

    changed: list[Destination] = []
    for route in routes:
        try:
            slot = int(route.get("i"))
        except (TypeError, ValueError):
            continue
        name = str(route.get("n") or f"Route {slot}")[:100]
        count = int(route.get("c") or 0)
        qr_count = int(route.get("q") or 0)
        room = route.get("r")

        dest = existing.get(slot)
        if dest is None:
            dest = Destination(
                name=name,
                robot_id=str(robot.id),
                map_id=None,
                route_slot=slot,
                x=0.0,
                y=0.0,
                theta=0.0,
                is_home=_looks_home(name),
            )
            db.add(dest)
            existing[slot] = dest
        else:
            dest.name = name
            dest.is_home = _looks_home(name)

        # Keep descriptive metadata on the row.
        dest.route_steps = count
        dest.route_checkpoints = qr_count
        dest.route_room = int(room) if isinstance(room, (int, float)) else None
        changed.append(dest)

    if commit:
        await db.commit()
    else:
        await db.flush()

    logger.info("Synced %d rover routes for %s", len(changed), robot.name)
    return changed


async def build_route_payload(robot: Robot, client: Any) -> dict[str, Any]:
    """Fetch the route list and each saved polyline from the rover."""
    info = await client.info()
    status = await client.status()
    routes = route_list(info) or route_list(status)
    maps: dict[int, dict[str, Any]] = {}
    for route in routes:
        try:
            slot = int(route.get("i"))
        except (TypeError, ValueError):
            continue
        try:
            maps[slot] = await client.route_map(slot)
        except Exception:
            continue
    return {"info": info, "status": status, "routes": routes, "maps": maps}
