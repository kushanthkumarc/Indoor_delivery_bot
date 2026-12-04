# Design Document — Autonomous Indoor Delivery Robot Backend

## Overview

The backend is a Python/FastAPI application that acts as the authoritative control plane for the indoor delivery robot system. It exposes a REST API and WebSocket server consumed by the web application, and maintains a persistent rosbridge WebSocket connection to the robot. All business logic (state machines, safety invariants, nav goal lifecycle) lives server-side. The robot is a passive executor that receives commands and reports telemetry.

The stack:
- **Runtime**: Python 3.12, FastAPI + Uvicorn
- **Database**: PostgreSQL 16 (primary persistence), Redis 7 (pub/sub, token blacklist, rate limiting)
- **WebSocket**: FastAPI native WebSocket (dashboard clients) + `websockets` library (rosbridge client to robot)
- **Auth**: JWT (PyJWT) for web app users, static API key for robot
- **Migrations**: Alembic
- **Deployment**: Docker Compose (single-server, offline-capable)

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                        Web Application                          │
│              (REST + WebSocket dashboard client)                │
└────────────────────────┬────────────────────────────────────────┘
                         │ HTTPS / WSS
┌────────────────────────▼────────────────────────────────────────┐
│                     FastAPI Backend                             │
│                                                                 │
│  ┌─────────────┐  ┌──────────────┐  ┌──────────────────────┐  │
│  │ Auth Module │  │  REST Routes │  │  WS Dashboard Hub    │  │
│  │  (Module 0) │  │  (M1–M4, M6) │  │     (Module 2)       │  │
│  └─────────────┘  └──────┬───────┘  └──────────┬───────────┘  │
│                           │                     │              │
│  ┌────────────────────────▼─────────────────────▼───────────┐  │
│  │               Core Services Layer                        │  │
│  │  ┌─────────────┐ ┌───────────────┐ ┌─────────────────┐  │  │
│  │  │  Delivery   │ │   Safety      │ │  Mapping        │  │  │
│  │  │  State      │ │   Manager     │ │  Session Svc    │  │  │
│  │  │  Machine    │ │   (Module 6)  │ │  (Module 1)     │  │  │
│  │  │  (Module 4) │ └───────────────┘ └─────────────────┘  │  │
│  │  └──────┬──────┘                                         │  │
│  │         │                                                 │  │
│  │  ┌──────▼──────────────────────────────────────────────┐ │  │
│  │  │         Nav2 Bridge (Module 5)                      │ │  │
│  │  │   rosbridge WebSocket client / Mock transport       │ │  │
│  │  └──────────────────────────────────────────────────── ┘ │  │
│  └───────────────────────────────────────────────────────────┘  │
│                                                                 │
│  ┌──────────────────────┐   ┌─────────────────────────────┐    │
│  │     PostgreSQL        │   │           Redis              │    │
│  │  (all persistent data)│   │  (pub/sub, blacklist, rate)  │    │
│  └──────────────────────┘   └─────────────────────────────┘    │
└─────────────────────────────────────────────────────────────────┘
                         │ WS (rosbridge protocol)
┌────────────────────────▼────────────────────────────────────────┐
│              Robot (Android / ROS 2 / rosbridge server)         │
└─────────────────────────────────────────────────────────────────┘
```

### Data Flow — Delivery Lifecycle

```
Web App → POST /deliveries → DeliveryService → StateMachine(IDLE→GO_TO_DESTINATION)
       → Nav2Bridge.send_goal(destination_pose)
       → rosbridge WS → Robot executes navigation
       → Robot publishes /feedback → Nav2Bridge receives → StateMachine updates
       → Robot arrives → StateMachine(GO_TO_DESTINATION→ARRIVED)
       → Web App confirms pickup → StateMachine(ARRIVED→DELIVERED)
       → Nav2Bridge.send_goal(home_pose) → StateMachine(DELIVERED→RETURN_HOME)
       → Robot arrives home → StateMachine(RETURN_HOME→HOME→IDLE)
```

---

## Components and Interfaces

### Module 0 — Auth

**Files**: `app/auth/router.py`, `app/auth/service.py`, `app/auth/dependencies.py`

```
AuthService
  ├── register_user(admin_user, payload) → User
  ├── login(email, password) → (access_token, refresh_token)
  ├── refresh(refresh_token) → access_token
  ├── logout(refresh_token) → void
  ├── get_current_user(token) → User
  └── require_role(role) → Dependency

RobotAuthMiddleware
  └── validate_api_key(X-Robot-API-Key) → Robot
```

**API Endpoints**:

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| POST | /auth/register | ADMIN JWT | Create USER account |
| POST | /auth/login | None | Email+password → tokens |
| POST | /auth/refresh | None (cookie) | New access token |
| POST | /auth/logout | JWT | Invalidate refresh token |
| GET | /auth/me | JWT | Current user profile |
| POST | /admin/users | ADMIN JWT | Create user with role |
| GET | /admin/users | ADMIN JWT | List all users |
| PATCH | /admin/users/:id | ADMIN JWT | Update role/status |
| DELETE | /admin/users/:id | ADMIN JWT | Soft-delete user |

**JWT Payload**:
```json
{
  "sub": "user_uuid",
  "email": "user@example.com",
  "role": "ADMIN | USER",
  "iat": 1234567890,
  "exp": 1234568790
}
```

---

### Module 1 — Mapping Session Management

**Files**: `app/mapping/router.py`, `app/mapping/service.py`, `app/mapping/models.py`

```
MappingSessionService
  ├── create_session(robot_id) → MappingSession
  ├── start_session(session_id) → MappingSession
  ├── pause_session(session_id) → MappingSession
  ├── resume_session(session_id) → MappingSession
  ├── finish_session(session_id) → MappingSession
  ├── handle_pose_update(session_id, pose) → void
  ├── handle_slam_status(session_id, status) → void
  └── get_sessions(filters) → List[MappingSession]
```

**State Machine**:
```
IDLE ──[start]──→ MAPPING ──[pause]──→ PAUSED
                    ↑                     │
                    └────[resume]─────────┘
                    │
                  [finish]
                    ↓
                 FINISHED
```

**API Endpoints**:

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| POST | /mapping/sessions | ADMIN | Create new session |
| GET | /mapping/sessions | ADMIN | List all sessions |
| GET | /mapping/sessions/:id | ADMIN | Get session detail |
| POST | /mapping/sessions/:id/start | ADMIN | Start session |
| POST | /mapping/sessions/:id/pause | ADMIN | Pause session |
| POST | /mapping/sessions/:id/resume | ADMIN | Resume session |
| POST | /mapping/sessions/:id/finish | ADMIN | Finish session |

**WebSocket Events** (robot → backend, via rosbridge):

| Event | Direction | Payload |
|-------|-----------|---------|
| `slam/pose_update` | robot→backend | `{ session_id, x, y, theta, timestamp }` |
| `slam/status_update` | robot→backend | `{ session_id, status: TRACKING\|LOST\|RELOCATING }` |

---

### Module 2 — Robot & Admin Dashboard API

**Files**: `app/dashboard/router.py`, `app/dashboard/ws_hub.py`, `app/dashboard/service.py`

```
DashboardWSHub
  ├── connect(websocket, user) → void
  ├── disconnect(websocket) → void
  ├── broadcast(event_type, payload) → void
  └── send_snapshot(websocket) → void

RobotStatusService
  ├── update_heartbeat(robot_id) → void
  ├── check_heartbeat_timeouts() → void  [background task, 1s interval]
  ├── get_robot_status(robot_id) → RobotStatus
  └── update_robot_state(robot_id, field, value) → void
```

**API Endpoints**:

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | /robot/status | ADMIN JWT | Full robot state snapshot |
| WS | /ws/dashboard | ADMIN JWT | Real-time robot events |

**WebSocket Events**:

| Event | Direction | Payload |
|-------|-----------|---------|
| `robot.status_snapshot` | server→client | Full robot state object |
| `robot.heartbeat` | robot→server | `{ robot_id, timestamp, battery_level }` |
| `robot.pose_update` | robot→server | `{ x, y, theta, timestamp }` |
| `robot.mode_change` | server→client | `{ mode: MANUAL\|AUTONOMOUS\|STOPPED }` |
| `robot.safety_update` | server→client | `{ safety_state, timestamp }` |
| `robot.offline` | server→client | `{ robot_id, last_seen }` |

---

### Module 3 — Destination Management

**Files**: `app/destinations/router.py`, `app/destinations/service.py`

```
DestinationService
  ├── create_destination(payload, map_id) → Destination
  ├── update_destination(id, payload) → Destination
  ├── delete_destination(id) → void
  ├── list_destinations(map_id?) → List[Destination]
  ├── get_destination(id) → Destination
  └── validate_coordinates(x, y, map_id) → bool
```

**API Endpoints**:

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| POST | /destinations | ADMIN | Create destination |
| GET | /destinations | ADMIN | List destinations |
| GET | /destinations/:id | ADMIN | Get destination |
| PATCH | /destinations/:id | ADMIN | Update destination |
| DELETE | /destinations/:id | ADMIN | Delete destination |

---

### Module 4 — Delivery State Machine

**Files**: `app/delivery/router.py`, `app/delivery/state_machine.py`, `app/delivery/service.py`

```
DeliveryStateMachine
  ├── dispatch(delivery_id) → void
  ├── on_robot_arrived(delivery_id) → void
  ├── on_pickup_confirmed(delivery_id, user) → void
  ├── on_returned_home(delivery_id) → void
  ├── on_emergency_stop(delivery_id) → void
  ├── on_timeout(delivery_id) → void
  └── _record_transition(delivery_id, from_state, to_state) → void
```

**State Machine**:
```
IDLE
  │
  └─[dispatch]──────────────────────────────────────────────┐
                                                            ↓
                                                  GO_TO_DESTINATION
                                                     │       │
                                              [arrived]  [timeout/fail]
                                                     ↓       ↓
                                                  ARRIVED  EMERGENCY_STOP
                                                     │
                                            [pickup confirmed]
                                                     ↓
                                                 DELIVERED
                                                     │
                                             [return home goal]
                                                     ↓
                                               RETURN_HOME
                                                     │
                                              [home arrived]
                                                     ↓
                                                   HOME
                                                     │
                                                  [reset]
                                                     ↓
                                                   IDLE

  (Any state) ──[safety event]──→ EMERGENCY_STOP
```

**API Endpoints**:

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| POST | /deliveries | USER or ADMIN | Book a delivery |
| GET | /deliveries | ADMIN | All deliveries |
| GET | /deliveries/mine | USER or ADMIN | Own deliveries |
| GET | /deliveries/:id | USER or ADMIN | Single delivery |
| POST | /deliveries/:id/dispatch | ADMIN | Dispatch to robot |
| POST | /deliveries/:id/confirm-pickup | USER or ADMIN | Confirm receipt |
| POST | /deliveries/:id/cancel | ADMIN | Cancel delivery |

---

### Module 5 — Nav2 Bridge

**Files**: `app/nav2/bridge.py`, `app/nav2/mock_bridge.py`, `app/nav2/goal_tracker.py`

```
Nav2Bridge (interface)
  ├── send_goal(destination: Pose) → goal_id
  ├── cancel_goal(goal_id) → void
  ├── get_goal_status(goal_id) → GoalStatus
  └── on_result(callback) → void

RosbridgeNav2Bridge(Nav2Bridge)   # real transport
MockNav2Bridge(Nav2Bridge)        # simulation transport

GoalTracker
  ├── track(goal_id, delivery_id, timeout_s) → void
  ├── on_feedback(goal_id, feedback) → void
  ├── on_result(goal_id, result) → void
  └── check_timeouts() → void  [background task]
```

**Nav2 Goal Lifecycle**:
```
PENDING → ACTIVE → SUCCEEDED
                 → FAILED
                 → CANCELLED
```

**rosbridge Message Schema** (NavigateToPose):
```json
{
  "op": "call_service",
  "service": "/navigate_to_pose",
  "args": {
    "pose": {
      "position": { "x": 1.0, "y": 2.0, "z": 0.0 },
      "orientation": { "x": 0.0, "y": 0.0, "z": 0.707, "w": 0.707 }
    }
  }
}
```

---

### Module 6 — Safety Manager

**Files**: `app/safety/manager.py`, `app/safety/router.py`

```
SafetyManager
  ├── set_mode(mode: MANUAL|AUTONOMOUS|STOPPED, ack: bool) → void
  ├── trigger_emergency_stop(source, reason) → void
  ├── reset_emergency_stop(admin_user) → void
  ├── on_ws_disconnect(robot_id) → void
  ├── on_ws_reconnect(robot_id) → void
  └── validate_command(command_type) → bool
```

**API Endpoints**:

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| POST | /robot/mode | ADMIN | Switch control mode |
| POST | /robot/emergency-stop | ADMIN | Trigger emergency stop |
| POST | /robot/emergency-stop/reset | ADMIN | Reset emergency stop |
| GET | /robot/safety-state | ADMIN | Current safety state |

**Safety State Machine**:
```
SAFE ──[slow zone]──→ SLOW ──[clear]──→ SAFE
SAFE ──[obstacle]──→ REPLAN ──[resolved]──→ SAFE
(any) ──[emergency]──→ EMERGENCY_STOP ──[admin reset]──→ STOPPED
```

---

### Module 7 — Simulation Mode

**Files**: `app/simulation/mock_nav2.py`, `app/simulation/mock_slam.py`, `app/simulation/fault_injector.py`

```
MockNav2Bridge
  ├── send_goal(pose) → goal_id  [sleeps configurable delay, then fires result]
  └── cancel_goal(goal_id) → void

MockSlamPublisher
  └── run() → void  [background task, publishes fake poses at configured Hz]

FaultInjector
  ├── inject_slam_lost() → void
  ├── inject_nav2_timeout() → void
  └── inject_emergency_stop() → void
```

**Environment Variables for Simulation**:
```
SIMULATION_MODE=true
SIM_NAV_DELAY_S=5
SIM_NAV_SUCCESS_RATE=0.9
SIM_SLAM_HZ=10
SIM_PATH=scripted|random_walk
```

---

### Module 8 — Database Schema

**Files**: `app/db/models.py`, `alembic/versions/`

Full schema defined in the Data Models section below.

---

## Data Models

### users
| Column | Type | Constraints | Default |
|--------|------|-------------|---------|
| id | UUID | PK | gen_random_uuid() |
| email | VARCHAR(255) | UNIQUE, NOT NULL | — |
| password_hash | VARCHAR(255) | NOT NULL | — |
| name | VARCHAR(100) | NOT NULL | — |
| role | ENUM(ADMIN, USER) | NOT NULL | USER |
| is_active | BOOLEAN | NOT NULL | true |
| created_at | TIMESTAMPTZ | NOT NULL | now() |
| updated_at | TIMESTAMPTZ | NOT NULL | now() |

### robots
| Column | Type | Constraints | Default |
|--------|------|-------------|---------|
| id | UUID | PK | gen_random_uuid() |
| name | VARCHAR(100) | NOT NULL | — |
| api_key_hash | VARCHAR(255) | NOT NULL | — |
| status | ENUM(ONLINE, OFFLINE) | NOT NULL | OFFLINE |
| control_mode | ENUM(MANUAL, AUTONOMOUS, STOPPED) | NOT NULL | STOPPED |
| safety_state | ENUM(SAFE, SLOW, REPLAN, EMERGENCY_STOP) | NOT NULL | SAFE |
| slam_state | ENUM(TRACKING, LOST, RELOCATING, IDLE) | NOT NULL | IDLE |
| battery_level | FLOAT | NULLABLE | null |
| last_seen | TIMESTAMPTZ | NULLABLE | null |
| firmware_version | VARCHAR(50) | NULLABLE | null |
| created_at | TIMESTAMPTZ | NOT NULL | now() |

### mapping_sessions
| Column | Type | Constraints | Default |
|--------|------|-------------|---------|
| id | UUID | PK | gen_random_uuid() |
| robot_id | UUID | FK → robots.id, NOT NULL | — |
| status | ENUM(IDLE, MAPPING, PAUSED, FINISHED) | NOT NULL | IDLE |
| elapsed_ms | BIGINT | NOT NULL | 0 |
| pose_update_count | INTEGER | NOT NULL | 0 |
| last_pose_json | JSONB | NULLABLE | null |
| slam_status | ENUM(TRACKING, LOST, RELOCATING) | NULLABLE | null |
| map_data_ref | VARCHAR(500) | NULLABLE | null |
| started_at | TIMESTAMPTZ | NULLABLE | null |
| paused_at | TIMESTAMPTZ | NULLABLE | null |
| finished_at | TIMESTAMPTZ | NULLABLE | null |
| created_at | TIMESTAMPTZ | NOT NULL | now() |

### destinations
| Column | Type | Constraints | Default |
|--------|------|-------------|---------|
| id | UUID | PK | gen_random_uuid() |
| name | VARCHAR(100) | NOT NULL | — |
| map_id | UUID | FK → mapping_sessions.id, NOT NULL | — |
| x | FLOAT | NOT NULL | — |
| y | FLOAT | NOT NULL | — |
| theta | FLOAT | NOT NULL | — |
| is_home | BOOLEAN | NOT NULL | false |
| created_at | TIMESTAMPTZ | NOT NULL | now() |
| updated_at | TIMESTAMPTZ | NOT NULL | now() |

### deliveries
| Column | Type | Constraints | Default |
|--------|------|-------------|---------|
| id | UUID | PK | gen_random_uuid() |
| robot_id | UUID | FK → robots.id, NOT NULL | — |
| destination_id | UUID | FK → destinations.id, NOT NULL | — |
| requester_id | UUID | FK → users.id, NOT NULL | — |
| status | ENUM(IDLE, GO_TO_DESTINATION, ARRIVED, DELIVERED, RETURN_HOME, HOME, EMERGENCY_STOP) | NOT NULL | IDLE |
| state_history_json | JSONB | NOT NULL | [] |
| nav_goal_id | VARCHAR(100) | NULLABLE | null |
| created_at | TIMESTAMPTZ | NOT NULL | now() |
| delivered_at | TIMESTAMPTZ | NULLABLE | null |
| completed_at | TIMESTAMPTZ | NULLABLE | null |

### events (append-only audit log)
| Column | Type | Constraints | Default |
|--------|------|-------------|---------|
| id | UUID | PK | gen_random_uuid() |
| robot_id | UUID | FK → robots.id, NULLABLE | null |
| user_id | UUID | FK → users.id, NULLABLE | null |
| type | VARCHAR(100) | NOT NULL | — |
| payload_json | JSONB | NOT NULL | {} |
| severity | ENUM(INFO, WARN, ERROR, CRITICAL) | NOT NULL | INFO |
| created_at | TIMESTAMPTZ | NOT NULL | now() |

**Note**: No UPDATE or DELETE operations are permitted on the events table. Enforced via application layer and database-level trigger.

---

## Error Handling

### Auth Errors
| Scenario | HTTP Code | Response |
|----------|-----------|----------|
| Invalid credentials | 401 | `{ "error": "INVALID_CREDENTIALS" }` |
| Expired access token | 401 | `{ "error": "TOKEN_EXPIRED" }` |
| Invalid/blacklisted refresh token | 401 | `{ "error": "INVALID_REFRESH_TOKEN" }` |
| Insufficient role | 403 | `{ "error": "FORBIDDEN" }` |
| Rate limit exceeded | 429 | `{ "error": "RATE_LIMITED", "retry_after": 900 }` |
| Inactive account | 403 | `{ "error": "ACCOUNT_DISABLED" }` |

### State Machine Errors
| Scenario | HTTP Code | Response |
|----------|-----------|----------|
| Invalid state transition | 422 | `{ "error": "INVALID_TRANSITION", "current_state": "...", "requested": "..." }` |
| Session conflict | 409 | `{ "error": "SESSION_ACTIVE" }` |
| Delivery in wrong state | 409 | `{ "error": "DELIVERY_NOT_DISPATCHABLE" }` |
| Robot not in autonomous mode | 409 | `{ "error": "ROBOT_NOT_AUTONOMOUS" }` |

### Navigation Errors
| Scenario | System Response |
|----------|-----------------|
| Nav2 goal timeout | Cancel goal → trigger recovery → log ERROR event |
| rosbridge disconnect during nav | Mark goal FAILED → EMERGENCY_STOP → log CRITICAL |
| Nav2 goal failed | Notify state machine → log ERROR → attempt recovery |
| Goal cancellation confirmed | Transition delivery to appropriate recovery state |

### Safety Errors
| Scenario | System Response |
|----------|-----------------|
| Manual command while AUTONOMOUS | Reject with HTTP 409, log WARN |
| Any command during EMERGENCY_STOP | Reject with HTTP 423 (Locked), log WARN |
| WS disconnect | Set mode STOPPED, log CRITICAL, broadcast to dashboard |

---

## Testing Strategy

### Unit Tests
- `AuthService`: token generation, bcrypt hashing, role checks, rate limit logic
- `MappingSessionService`: state transition validity, elapsed time accumulation
- `DeliveryStateMachine`: all state transitions, timeout handling, emergency paths
- `SafetyManager`: mode exclusivity, emergency stop override, command rejection
- `DestinationService`: coordinate bounds validation, Home protection

### Integration Tests
- Auth flow: register → login → refresh → logout → verify blacklist
- Full delivery lifecycle with `MockNav2Bridge`
- WebSocket hub: connect → receive snapshot → receive broadcast → disconnect
- Mapping session: create → start → pose updates → pause → resume → finish

### Contract Tests
- rosbridge message schemas validated against robot protocol
- JWT payload structure validation

---

## Non-Functional Requirements

| Concern | Target |
|---------|--------|
| REST API P99 latency | < 100ms for all non-navigation endpoints |
| WebSocket broadcast latency | < 50ms from event to all connected clients |
| Heartbeat timeout detection | Within 6 seconds of last heartbeat |
| Database write durability | fsync on commit — no data loss on crash |
| Token blacklist lookup | < 5ms (Redis in-memory) |
| Concurrent dashboard WebSocket clients | ≥ 20 simultaneous connections |
| Offline operation | Full functionality with no internet access |
| Server restart recovery | All state restored from PostgreSQL < 5s |
| Simulation mode overhead | Zero — mock replaces transport only, not logic |

---

## Out of Scope

- STM32 motor control firmware
- ORB-SLAM3 configuration and tuning
- ESP32 sensor firmware
- Nav2 costmap and planner configuration
- Physical robot hardware setup
- OAuth / social login
- Multi-tenancy
- Cloud deployment or Kubernetes
- Email-based password reset
- Two-factor authentication
- Mobile application (web app only)
- Video streaming from robot cameras
