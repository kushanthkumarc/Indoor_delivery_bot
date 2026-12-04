from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
import logging
import os
from pathlib import Path

from app.admin.robots import router as admin_robots_router
from app.admin.router import router as admin_router
from app.auth.router import router as auth_router
from app.dashboard.router import router as dashboard_router
from app.dashboard.tickets import router as dashboard_tickets_router
from app.delivery.router import router as delivery_router
from app.destinations.router import router as destinations_router
from app.events.router import router as events_router
from app.mapping.router import router as mapping_router
from app.robot.router import router as robot_console_router
from app.network import router as network_router
from app.safety.router import router as safety_router
from app.auth.service import hash_password
from app.core.config import settings
from app.db.models import Robot, RobotStatus, User, UserRole
from app.db.redis import close_redis
from app.db.session import AsyncSessionLocal

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Indoor Delivery Robot Backend",
    version="0.1.0",
    debug=settings.DEBUG,
)

_cors_origins = [origin.strip() for origin in settings.CORS_ORIGINS.split(",") if origin.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(admin_robots_router)
app.include_router(events_router)
app.include_router(mapping_router)
app.include_router(dashboard_router)
app.include_router(dashboard_tickets_router)
app.include_router(destinations_router)
app.include_router(safety_router)
app.include_router(delivery_router)
app.include_router(robot_console_router)
app.include_router(network_router)

if settings.SIMULATION_MODE:
    app.include_router(sim_router)


def _mount_console() -> None:
    """Serve the 3D operator console.

    The console lives with the Android app (``Frontend/web``).  It is served
    from the backend so the laptop browser and the phone show exactly the
    same page.  A missing folder must never stop the backend from starting.
    """
    candidates = []
    env_dir = os.environ.get("WEB_CONSOLE_DIR")
    if env_dir:
        candidates.append(Path(env_dir))
    here = Path(__file__).resolve().parents[2]
    candidates.append(here / "Autonomus_boty" / "Frontend" / "web")
    candidates.append(Path(__file__).resolve().parents[1] / "web")

    for candidate in candidates:
        try:
            if candidate.is_dir() and (candidate / "console.html").is_file():
                app.mount(
                    "/console",
                    StaticFiles(directory=str(candidate), html=True),
                    name="console",
                )
                logger.info("3D console served from %s", candidate)
                return
        except Exception:  # pragma: no cover - defensive
            continue
    logger.warning(
        "3D console not found. Set WEB_CONSOLE_DIR to the folder that holds console.html."
    )


_mount_console()


# ---------------------------------------------------------------------------
# Startup / shutdown
# ---------------------------------------------------------------------------


async def _send_rover_estop() -> None:
    """Broadcast the physical E-stop to every ESP32 rover we know about."""
    from app.robot.client import Esp32Client

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Robot))
        robots = result.scalars().all()

    for robot in robots:
        if (robot.platform or "ESP32").upper() != "ESP32":
            continue
        client = Esp32Client(
            base_url=robot.base_url or settings.ROBOT_BASE_URL,
            api_user=robot.api_user,
            api_password=robot.api_password,
        )
        try:
            await client.estop()
        except Exception:
            # A powered-off rover cannot receive the stop. The database
            # safety state is still set so the UI shows the true request.
            pass


async def _send_rover_reset() -> None:
    """Clear the rover's latched E-STOP so it can move again."""
    from app.robot.client import Esp32Client

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Robot))
        robots = result.scalars().all()

    for robot in robots:
        if (robot.platform or "ESP32").upper() != "ESP32":
            continue
        client = Esp32Client(
            base_url=robot.base_url or settings.ROBOT_BASE_URL,
            api_user=robot.api_user,
            api_password=robot.api_password,
        )
        try:
            await client.reset_estop()
        except Exception:
            # The rover may be off. The backend state is reset either way.
            pass


async def _ensure_robot() -> None:
    """Configure the single demo rover record.

    The rover is one physical ESP32, so the backend keeps exactly one ESP32
    robot row. A leftover row from earlier testing is reused instead of
    creating a second rover the operator would have to choose between.
    """
    if not settings.AUTO_PROVISION_ROBOT:
        return
    async with AsyncSessionLocal() as session:
        existing = await session.execute(
            select(Robot).where(Robot.platform == settings.DEFAULT_ROBOT_PLATFORM)
        )
        robot = existing.scalars().first()
        if robot is None:
            any_robot = await session.execute(
                select(Robot).order_by(Robot.created_at.asc())
            )
            robot = any_robot.scalars().first()
            if robot is None:
                robot = Robot(
                    name=settings.AUTO_ROBOT_NAME,
                    api_key_hash=hash_password(settings.ROBOT_API_KEY),
                    platform=settings.DEFAULT_ROBOT_PLATFORM,
                    base_url=settings.ROBOT_BASE_URL,
                    status=RobotStatus.OFFLINE,
                )
                session.add(robot)
            else:
                robot.platform = settings.DEFAULT_ROBOT_PLATFORM
                robot.name = settings.AUTO_ROBOT_NAME
        if not robot.base_url:
            robot.base_url = settings.ROBOT_BASE_URL
        await session.commit()


@app.on_event("startup")
async def on_startup() -> None:
    import asyncio
    import logging

    logger = logging.getLogger(__name__)

    # 1. Run DB migrations first (idempotent — no-op if already at head).
    #    A broken database must not stop the process: every DB endpoint
    #    returns a clean 5xx instead of the whole server refusing to boot.
    try:
        from app.core.startup import run_in_thread

        await asyncio.get_event_loop().run_in_executor(None, run_in_thread)
    except Exception:
        logger.exception("Database migration failed; starting in degraded mode")

    try:
        await _seed_first_admin()
    except Exception:
        logger.exception("Admin seeding failed; starting in degraded mode")

    try:
        await _ensure_robot()
    except Exception:
        logger.exception("Robot auto-provisioning failed")

    # Sync safety state from DB (Requirement 7.1)
    from app.safety.manager import safety_manager

    try:
        await safety_manager.sync_from_db()
    except Exception:
        logger.exception("Safety state sync failed")

    # Wire dashboard hub + real rover E-stop sender
    from app.dashboard.ws_hub import hub

    safety_manager.set_hub(hub)
    safety_manager.set_stop_command_sender(_send_rover_estop)
    safety_manager.set_reset_command_sender(_send_rover_reset)

    # Start heartbeat timeout monitor (Requirement 3.1)
    from app.dashboard.service import status_service

    try:
        status_service.start_monitor()
    except Exception:
        logger.exception("Heartbeat monitor failed to start")

    # Start ESP32 polling (the demo path) or the ROS bridge.
    if settings.TELEMETRY_ENABLED:
        from app.robot.telemetry import telemetry_poller

        telemetry_poller.start()
        app.state.telemetry_poller = telemetry_poller

    if settings.SIMULATION_MODE:
        from app.simulation.mock_slam import MockSlamPublisher

        mock_mapping_service = None
        publisher = MockSlamPublisher(mock_mapping_service)
        publisher.start()
        app.state.mock_slam_publisher = publisher
    elif await _rosbridge_needed():
        from app.nav2.bridge import RosbridgeNav2Bridge
        from app.nav2.runtime import set_nav2_bridge
        from app.rosbridge.client import RosbridgeClient

        client = RosbridgeClient()
        bridge = RosbridgeNav2Bridge(client.send)
        client.register_handler(bridge.handle_message)
        set_nav2_bridge(bridge)
        client.start()
        app.state.rosbridge_client = client


async def _rosbridge_needed() -> bool:
    """Only the Nav2 path needs rosbridge.

    The ESP32 rover drives itself from a saved route, so a rosbridge client
    would only produce connection noise and spurious safety events.
    """
    if settings.ROSBRIDGE_ENABLED is not None:
        return settings.ROSBRIDGE_ENABLED
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Robot).order_by(Robot.created_at.asc()).limit(1)
        )
        robot = result.scalars().first()
    if robot is None:
        return False
    return (robot.platform or "ESP32").upper() != "ESP32"


async def _seed_first_admin() -> None:
    """
    Create the first SUPER_ADMIN account from env vars if no admin exists yet.
    Requirement 1.1
    """
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(User)
            .where(User.role.in_([UserRole.ADMIN, UserRole.SUPER_ADMIN]))
            .limit(1)
        )
        if result.scalar_one_or_none() is not None:
            return  # Admin already exists

        configured = set(settings.model_fields_set) | set(os.environ)
        if not {"ADMIN_EMAIL", "ADMIN_PASSWORD"}.issubset(configured):
            raise RuntimeError(
                "No active ADMIN exists; provision the first administrator with "
                "ADMIN_EMAIL and ADMIN_PASSWORD before startup"
            )

        admin = User(
            email=settings.ADMIN_EMAIL,
            password_hash=hash_password(settings.ADMIN_PASSWORD),
            name="Admin",
            role=UserRole.SUPER_ADMIN,
            is_active=True,
        )
        session.add(admin)
        await session.commit()


@app.on_event("shutdown")
async def on_shutdown() -> None:
    # Stop heartbeat monitor
    from app.dashboard.service import status_service

    status_service.stop_monitor()

    poller = getattr(app.state, "telemetry_poller", None)
    if poller is not None:
        await poller.stop()

    if hasattr(app.state, "mock_slam_publisher") and app.state.mock_slam_publisher:
        app.state.mock_slam_publisher.stop()

    if hasattr(app.state, "rosbridge_client") and app.state.rosbridge_client:
        app.state.rosbridge_client.stop()

    await close_redis()


# ---------------------------------------------------------------------------
# Exception Handlers
# ---------------------------------------------------------------------------
from fastapi import Request
from fastapi.responses import JSONResponse
from app.delivery.state_machine import InvalidTransitionError

@app.exception_handler(InvalidTransitionError)
async def invalid_transition_exception_handler(request: Request, exc: InvalidTransitionError):
    return JSONResponse(
        status_code=422,
        content={"error": "INVALID_TRANSITION", "message": str(exc)},
    )


from app.robot.client import RobotUnavailable


@app.exception_handler(RobotUnavailable)
async def robot_unavailable_exception_handler(request: Request, exc: RobotUnavailable):
    """A powered-off rover is a 503, never a 500 or a crashed server."""
    return JSONResponse(
        status_code=503,
        content={"error": "ROBOT_UNREACHABLE", "message": str(exc)},
    )


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/ready")
async def readiness() -> dict:
    """Dependency readiness; unlike /health this checks MySQL and Redis."""
    checks = {"database": False, "redis": False}
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        checks["database"] = True
    except Exception:
        pass
    try:
        checks["redis"] = bool(await (await get_redis()).ping())
    except Exception:
        pass
    if not all(checks.values()):
        raise HTTPException(status_code=503, detail={"status": "not_ready", "checks": checks})
    return {"status": "ready", "checks": checks}
