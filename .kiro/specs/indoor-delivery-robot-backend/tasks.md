# Implementation Plan

- [x] 1. Project scaffolding and infrastructure setup





  - Initialize FastAPI project structure: `app/`, `alembic/`, `tests/`, `docker-compose.yml`
  - Create `app/core/config.py` with Pydantic Settings for all env vars (`DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `ROBOT_API_KEY`, `SIMULATION_MODE`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, etc.)
  - Set up `app/db/session.py` with SQLAlchemy async engine and session factory
  - Set up `app/db/redis.py` with Redis async client
  - Create `docker-compose.yml` with FastAPI app, PostgreSQL 16, Redis 7 services
  - Create `alembic.ini` and `alembic/env.py` wired to async SQLAlchemy
  - _Requirements: 9.7_
-

- [x] 2. Database models and initial migration





- [x] 2.1 Define all SQLAlchemy ORM models

  - Create `app/db/models.py` with all 6 tables: `users`, `robots`, `mapping_sessions`, `destinations`, `deliveries`, `events`
  - Define all ENUMs as Python `enum.Enum` and SQLAlchemy `Enum` types
  - Implement all FK relationships, indexes, and constraints per schema
  - Add `updated_at` auto-update triggers via SQLAlchemy `onupdate`
  - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.8_


- [x] 2.2 Create and apply initial Alembic migration

  - Run `alembic revision --autogenerate` to generate migration from models
  - Add database-level append-only protection for events table (trigger or rule)
  - Apply migration: `alembic upgrade head`
  - _Requirements: 9.7, 9.6_

- [ ]* 2.3 Write unit tests for model constraints
  - Test FK violations are rejected
  - Test ENUM constraints
  - Test append-only enforcement on events table
  - _Requirements: 9.6, 9.8_

- [x] 3. Module 0 — Authentication & Authorization





- [x] 3.1 Implement core auth service and JWT utilities


  - Create `app/auth/jwt.py`: `create_access_token()`, `create_refresh_token()`, `decode_token()`
  - Create `app/auth/service.py`: `hash_password()`, `verify_password()`, `authenticate_user()`
  - Implement Redis-backed refresh token blacklist: `blacklist_token()`, `is_blacklisted()`
  - Implement Redis-backed login rate limiter: 5 attempts per 15 min per IP
  - _Requirements: 1.3, 1.4, 1.5, 1.8, 1.14_

- [x] 3.2 Implement auth dependencies and route guards


  - Create `app/auth/dependencies.py`: `get_current_user()`, `require_admin()`, `require_role()`
  - Create `app/auth/robot_auth.py`: `validate_robot_api_key()` middleware
  - _Requirements: 1.6, 1.7, 1.9_

- [x] 3.3 Implement auth API endpoints


  - Create `app/auth/router.py` with: `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `GET /auth/me`
  - Set refresh token as httpOnly, Secure, SameSite=Strict cookie
  - Write auth events to events table on login, logout, failed attempt
  - _Requirements: 1.3, 1.4, 1.5, 1.10, 1.15_

- [x] 3.4 Implement admin user management endpoints and first-admin seeding


  - Create `app/admin/router.py` with: `POST /admin/users`, `GET /admin/users`, `PATCH /admin/users/:id`, `DELETE /admin/users/:id`
  - Implement soft-delete: set `is_active=false`, preserve delivery records
  - Add startup event handler in `app/main.py` to seed first ADMIN from env vars if no admin exists
  - _Requirements: 1.1, 1.2, 1.11, 1.12, 1.13_

- [ ] 3.5 Write integration tests for auth flows





  - Test login → access token → refresh → logout → verify blacklist
  - Test rate limiting triggers on 6th failed attempt
  - Test role guard returns 403 for USER on ADMIN routes
  - _Requirements: 1.6, 1.7, 1.8_

- [x] 4. Module 8 — Events audit log service





  - Create `app/events/service.py` with `log_event(type, severity, payload, robot_id?, user_id?)` — used by all other modules
  - Create `GET /events` endpoint (ADMIN only) with filters: severity, type, robot_id, user_id, date range, pagination
  - _Requirements: 9.6, 9.10, 1.10, 7.7_

- [x] 5. Module 1 — Mapping Session Management






- [x] 5.1 Implement mapping session service with state machine

  - Create `app/mapping/service.py` with all transitions: `create`, `start`, `pause`, `resume`, `finish`
  - Implement elapsed time accumulation across pause/resume cycles using `started_at`, `paused_at`, and stored `elapsed_ms`
  - Validate state transitions and raise `InvalidTransitionError` on invalid moves
  - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.8, 2.11_


- [x] 5.2 Implement mapping session API endpoints

  - Create `app/mapping/router.py` with all 7 endpoints (create, list, get, start, pause, resume, finish)
  - Enforce ADMIN-only access via route dependency
  - Return HTTP 409 if a session is already in MAPPING status when a new start is requested
  - _Requirements: 2.1, 2.9, 2.10_


- [x] 5.3 Implement rosbridge pose/SLAM event handlers for mapping

  - Create handlers in `app/mapping/handlers.py`: `handle_pose_update()`, `handle_slam_status_update()`
  - Increment `pose_update_count` and update `last_pose_json` atomically on each pose event
  - _Requirements: 2.6, 2.7_

- [ ]* 5.4 Write unit tests for mapping session state machine
  - Test all valid transitions succeed
  - Test invalid transitions raise errors
  - Test elapsed time calculation across multiple pause/resume cycles
  - _Requirements: 2.3, 2.4, 2.11_

- [x] 6. Module 2 — Robot Dashboard & WebSocket Hub





- [x] 6.1 Implement WebSocket dashboard hub


  - Create `app/dashboard/ws_hub.py` with `DashboardWSHub`: connect, disconnect, broadcast, send_snapshot
  - Implement connection manager that sends current robot state snapshot on connect
  - _Requirements: 3.2, 3.7_


- [x] 6.2 Implement robot status service and heartbeat monitor

  - Create `app/dashboard/service.py` with `RobotStatusService`
  - Implement `update_heartbeat()` to update `last_seen` in DB and Redis
  - Implement background task `check_heartbeat_timeouts()` running every 1s — marks robot OFFLINE if `last_seen` > 5s ago and broadcasts `robot.offline` event
  - _Requirements: 3.1, 3.2_


- [x] 6.3 Implement dashboard REST and WebSocket endpoints

  - Create `app/dashboard/router.py` with `GET /robot/status` and `WS /ws/dashboard`
  - Wire heartbeat handler for incoming robot heartbeat messages
  - Persist control mode, safety state, and pose updates to DB; broadcast to all hub clients
  - _Requirements: 3.3, 3.4, 3.5, 3.6_

- [x] 7. Module 3 — Destination Management





  - Create `app/destinations/service.py` with CRUD and `validate_coordinates(x, y, map_id)`
  - Coordinate validation: query the finished mapping session bounds (min/max x,y from pose history or stored bounds)
  - Protect Home destination: raise error on delete if `is_home=true`
  - Protect destinations referenced by active deliveries on delete
  - Create `app/destinations/router.py` with all 5 CRUD endpoints (ADMIN only)
  - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8_


- [x] 8. Module 5 — Nav2 Bridge















- [x] 8.1 Define Nav2Bridge interface and implement rosbridge transport







  - Create `app/nav2/bridge.py` with abstract `Nav2Bridge` interface: `send_goal()`, `cancel_goal()`, `get_goal_status()`
  - Implement `RosbridgeNav2Bridge(Nav2Bridge)` that sends rosbridge-protocol JSON over the robot WebSocket connection
  - Implement result/feedback callbacks that notify the goal tracker
  - _Requirements: 6.1, 6.2, 6.8_

- [x] 8.2 Implement goal tracker with timeout management

  - Create `app/nav2/goal_tracker.py` with `GoalTracker`
  - Track active goals with `delivery_id`, timeout deadline, and current status
  - Background task `check_timeouts()` every 1s — cancel expired goals and trigger error recovery
  - On goal result: call registered delivery state machine callback
  - _Requirements: 6.3, 6.4, 6.5, 6.6, 6.7_

- [x] 8.3 Implement mock Nav2 bridge for simulation

  - Create `app/simulation/mock_nav2.py` implementing `Nav2Bridge`
  - Use `asyncio.sleep(SIM_NAV_DELAY_S)` then fire success/failure based on `SIM_NAV_SUCCESS_RATE`
  - Support `cancel_goal()` by cancelling the underlying asyncio task
  - _Requirements: 8.2, 8.6, 8.7_

- [x] 9. Module 6 — Safety Manager



- [x] 9.1 Implement safety manager core logic
  - Create `app/safety/manager.py` with `SafetyManager`
  - Implement mode exclusivity: `set_mode()` rejects switch if acknowledgment flag not present
  - Implement `trigger_emergency_stop()`: override mode, send STOP to robot, set DB state, broadcast
  - Implement `reset_emergency_stop()`: only allowed by ADMIN, transitions to STOPPED mode
  - Implement `validate_command()`: returns false for any command during EMERGENCY_STOP
  - _Requirements: 7.1, 7.2, 7.4, 7.8_

- [x] 9.2 Implement WebSocket disconnect/reconnect safety handling
  - In `on_ws_disconnect()`: set mode to STOPPED, attempt final STOP command, log CRITICAL event
  - In `on_ws_reconnect()`: clear cached mode, require explicit mode re-selection via API before any operation
  - _Requirements: 7.5, 7.6_

- [x] 9.3 Implement safety API endpoints
  - Create `app/safety/router.py` with: `POST /robot/mode`, `POST /robot/emergency-stop`, `POST /robot/emergency-stop/reset`, `GET /robot/safety-state`
  - Reject manual commands with HTTP 409 when AUTONOMOUS is active
  - Reject all commands with HTTP 423 when EMERGENCY_STOP is active
  - _Requirements: 7.3, 7.4, 7.7_

- [x] 10. Module 4 — Delivery State Machine
- [x] 10.1 Implement delivery state machine
  - Create `app/delivery/state_machine.py` with `DeliveryStateMachine`
  - Implement all transitions with entry actions: `dispatch()` triggers Nav2 goal, `on_pickup_confirmed()` triggers return-home goal
  - `_record_transition()` appends `{ from, to, timestamp }` to `state_history_json` in DB
  - Register as callback receiver for Nav2Bridge goal results
  - _Requirements: 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9_

- [x] 10.2 Implement delivery API endpoints
  - Create `app/delivery/router.py` with all 7 endpoints
  - `POST /deliveries`: validate robot is AUTONOMOUS, destination exists, robot is ONLINE
  - `GET /deliveries/mine`: filter by `requester_id = current_user.id`
  - `POST /deliveries/:id/confirm-pickup`: validate delivery is in ARRIVED state
  - _Requirements: 5.1, 5.10, 5.11, 5.12_

- [x]* 10.3 Write integration tests for full delivery lifecycle
  - Boot with `SIMULATION_MODE=true`
  - Book delivery → dispatch → mock nav completes → confirm pickup → verify DELIVERED state
  - Test timeout path: mock nav never responds → verify EMERGENCY_STOP transition
  - _Requirements: 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.9_

- [x] 11. Module 7 — Simulation Mode wiring
  - Create `app/simulation/mock_slam.py`: background task publishing fake poses at `SIM_SLAM_HZ` Hz through the real `handle_pose_update()` handler
  - Create `app/simulation/fault_injector.py` with `inject_slam_lost()`, `inject_nav2_timeout()`, `inject_emergency_stop()` — each calls the real service handlers
  - Create `app/simulation/router.py` with `POST /sim/inject-fault` (ADMIN only, only active when `SIMULATION_MODE=true`)
  - Wire transport selection in `app/main.py`: if `SIMULATION_MODE=true` inject `MockNav2Bridge`, else inject `RosbridgeNav2Bridge`
  - _Requirements: 8.1, 8.3, 8.4, 8.5, 8.6, 8.7, 8.8_

- [x] 12. rosbridge WebSocket client connection manager
  - Create `app/rosbridge/client.py`: persistent WebSocket client that connects to the robot's rosbridge server URL
  - Implement auto-reconnect with exponential backoff
  - On connect: register with SafetyManager via `on_ws_reconnect()`
  - On disconnect: notify SafetyManager via `on_ws_disconnect()`
  - Implement message router: dispatch incoming rosbridge messages to registered handlers (pose updates, SLAM status, Nav2 feedback, heartbeat)
  - _Requirements: 6.7, 7.5, 7.6, 3.1_

- [x] 13. Application wiring and startup
  - Wire all routers into `app/main.py` with correct prefixes and tags
  - Register startup events: DB migration check, first-admin seeding, start background tasks (heartbeat monitor, goal timeout checker, mock SLAM if simulation)
  - Register shutdown events: cancel background tasks, close DB/Redis connections
  - Add global exception handlers for `InvalidTransitionError`, `ValidationError`, unhandled exceptions
  - Verify all route guards are applied correctly per the Route Guard Rules table
  - _Requirements: 1.1, 3.1, 6.2_
