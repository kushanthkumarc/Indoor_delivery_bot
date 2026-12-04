# Requirements Document

## Introduction

This document defines the server-side backend requirements for an Autonomous Indoor Delivery Robot system. The backend serves as the central control plane connecting a web application UI to a physical robot (Android phone running ROS 2 + ESP32 + STM32). It is responsible for persisting all system state, managing the autonomous delivery lifecycle, bridging Nav2 navigation goals through rosbridge WebSocket, and enforcing all safety invariants.

The system operates entirely on a local Wi-Fi network with no cloud dependency, supports two user roles (ADMIN and USER), and is built with Python/FastAPI + PostgreSQL + Redis.

---

## Requirements

### Requirement 1 — Authentication & Authorization (Module 0)

**User Story:** As a system administrator, I want a secure authentication system with role-based access control, so that only authorized users can operate the robot and manage deliveries.

#### Acceptance Criteria

1. WHEN the server starts for the first time THEN the system SHALL seed the first ADMIN account using `ADMIN_EMAIL` and `ADMIN_PASSWORD` environment variables if no admin exists.
2. WHEN an ADMIN calls `POST /auth/register` THEN the system SHALL create a new USER account with the provided name, email, and password.
3. WHEN a user calls `POST /auth/login` with valid credentials THEN the system SHALL return a JWT access token (15-minute expiry) and set a `refresh_token` httpOnly cookie (7-day expiry).
4. WHEN a user calls `POST /auth/refresh` with a valid refresh token cookie THEN the system SHALL issue a new access token without requiring re-login.
5. WHEN a user calls `POST /auth/logout` THEN the system SHALL invalidate the refresh token server-side by adding it to a Redis blacklist.
6. WHEN a request is made to a protected route without a valid Bearer token THEN the system SHALL return HTTP 401.
7. WHEN a USER attempts to access an ADMIN-only route THEN the system SHALL return HTTP 403.
8. WHEN a login attempt fails THEN the system SHALL increment a Redis counter per IP and block further attempts after 5 failures within 15 minutes, returning HTTP 429.
9. WHEN the robot makes API requests THEN the system SHALL authenticate it via a static `X-Robot-API-Key` header, not JWT.
10. WHEN any auth event occurs (login, logout, failed attempt, role change) THEN the system SHALL write an entry to the events audit log.
11. WHEN an ADMIN calls `PATCH /admin/users/:id` THEN the system SHALL allow promoting a USER to ADMIN or deactivating the account.
12. WHEN an ADMIN calls `DELETE /admin/users/:id` THEN the system SHALL soft-delete the user while preserving all associated delivery records.
13. IF a user account is deactivated THEN the system SHALL reject all subsequent login attempts from that account with HTTP 403.
14. WHEN a password is stored THEN the system SHALL hash it with bcrypt at a minimum cost factor of 12.
15. WHEN issuing a refresh token cookie THEN the system SHALL set it as httpOnly, Secure, and SameSite=Strict.

---

### Requirement 2 — Persistent Mapping Session Management (Module 1)

**User Story:** As an ADMIN, I want to manage SLAM mapping sessions that persist across server restarts, so that I can build and maintain accurate maps of the indoor environment.

#### Acceptance Criteria

1. WHEN an ADMIN calls `POST /mapping/sessions` THEN the system SHALL create a new mapping session with status `IDLE` and return its unique session ID.
2. WHEN an ADMIN starts a session THEN the system SHALL transition its status from `IDLE` to `MAPPING` and record the start timestamp.
3. WHEN an ADMIN pauses a session THEN the system SHALL transition status to `PAUSED` and record elapsed time accurately.
4. WHEN an ADMIN resumes a paused session THEN the system SHALL transition status to `MAPPING` and continue accumulating elapsed time from where it paused.
5. WHEN an ADMIN finishes a session THEN the system SHALL transition status to `FINISHED`, record the final elapsed time, and store the map data reference.
6. WHEN the robot sends a SLAM pose update THEN the system SHALL increment the `pose_update_count` and store the `last_pose` (x, y, theta) for the active session.
7. WHEN the robot reports a SLAM status change THEN the system SHALL mirror it in the active session record (`TRACKING | LOST | RELOCATING`).
8. WHEN the server restarts THEN the system SHALL restore all mapping session state from PostgreSQL — no session data shall be lost.
9. WHEN an ADMIN queries `GET /mapping/sessions` THEN the system SHALL return all historical sessions with their full metadata.
10. IF a mapping session is in `MAPPING` status and a new session start is requested THEN the system SHALL return HTTP 409 (conflict).
11. WHEN an invalid state transition is attempted (e.g., resuming a FINISHED session) THEN the system SHALL return HTTP 422 with a descriptive error.

---

### Requirement 3 — Robot & Admin Dashboard API (Module 2)

**User Story:** As an ADMIN, I want a real-time dashboard showing the robot's current state, so that I can monitor its status and respond to issues immediately.

#### Acceptance Criteria

1. WHEN the robot sends a heartbeat THEN the system SHALL update `last_seen` timestamp; if no heartbeat is received within 5 seconds THEN the system SHALL mark the robot as `OFFLINE`.
2. WHEN the robot status changes (online/offline, mode, safety state) THEN the system SHALL broadcast the update to all connected dashboard WebSocket clients.
3. WHEN an ADMIN queries `GET /robot/status` THEN the system SHALL return: online status, WebSocket connection state, battery level, control mode, SLAM state, current pose, and safety state.
4. WHEN the robot's control mode changes THEN the system SHALL persist the new mode (`MANUAL | AUTONOMOUS | STOPPED`) and broadcast it.
5. WHEN the robot sends a pose update THEN the system SHALL store it with a timestamp and forward it to subscribed WebSocket clients.
6. WHEN the robot reports a safety state change THEN the system SHALL persist it and immediately broadcast it to all admin dashboard clients.
7. WHEN a client connects to the dashboard WebSocket THEN the system SHALL immediately send the current full robot state snapshot.

---

### Requirement 4 — Destination Management (Module 3)

**User Story:** As an ADMIN, I want to manage named delivery destinations linked to map coordinates, so that users can select valid drop-off points when booking deliveries.

#### Acceptance Criteria

1. WHEN an ADMIN creates a destination THEN the system SHALL store name, x, y, theta (map frame), and `map_id`, and return the created record.
2. WHEN a destination is created or updated THEN the system SHALL validate that the provided coordinates fall within the bounds of an existing finished map.
3. WHEN an ADMIN attempts to delete the `Home` destination THEN the system SHALL return HTTP 400 — Home is a reserved destination and cannot be deleted.
4. WHEN the system initializes THEN the system SHALL ensure a `Home` destination exists (seeded or created by admin).
5. WHEN an ADMIN lists destinations THEN the system SHALL return all destinations linked to a specified `map_id` or all destinations if no filter is applied.
6. WHEN an ADMIN updates a destination THEN the system SHALL validate the new coordinates against the linked map bounds before saving.
7. WHEN a destination is deleted that is referenced by an active delivery THEN the system SHALL return HTTP 409 and refuse the deletion.
8. WHEN a destination is queried THEN the system SHALL return: id, name, x, y, theta, map_id, is_home flag, created_at, updated_at.

---

### Requirement 5 — Autonomous Delivery State Machine (Module 4)

**User Story:** As a USER or ADMIN, I want to book and track deliveries through a reliable state machine, so that packages are delivered autonomously with full auditability.

#### Acceptance Criteria

1. WHEN a USER or ADMIN books a delivery THEN the system SHALL create a delivery record with status `IDLE` and associate it with the requester and destination.
2. WHEN the delivery is dispatched THEN the system SHALL transition: `IDLE → GO_TO_DESTINATION` and trigger a Nav2 goal via Module 5.
3. WHEN the robot reports arrival at the destination THEN the system SHALL transition: `GO_TO_DESTINATION → ARRIVED`.
4. WHEN an authenticated user confirms pickup at the destination THEN the system SHALL transition: `ARRIVED → DELIVERED`.
5. WHEN the delivery is marked `DELIVERED` THEN the system SHALL trigger a return-home Nav2 goal and transition: `DELIVERED → RETURN_HOME`.
6. WHEN the robot reaches home THEN the system SHALL transition: `RETURN_HOME → HOME → IDLE`.
7. WHEN any safety event occurs THEN the system SHALL transition the delivery to `EMERGENCY_STOP` from any state.
8. WHEN each state transition occurs THEN the system SHALL record the transition in `state_history_json` with a UTC timestamp.
9. WHEN a state timeout is exceeded (default 120s per state, configurable) THEN the system SHALL trigger an error recovery flow or transition to `EMERGENCY_STOP`.
10. WHEN an ADMIN queries `GET /deliveries` THEN the system SHALL return all deliveries with full state history.
11. WHEN a USER queries `GET /deliveries/mine` THEN the system SHALL return only deliveries belonging to that user.
12. IF the robot is not in `AUTONOMOUS` mode THEN the system SHALL reject delivery dispatch requests with HTTP 409.

---

### Requirement 6 — Nav2 Integration Bridge (Module 5)

**User Story:** As the backend system, I want to proxy Nav2 NavigateToPose action goals through the rosbridge WebSocket, so that the delivery state machine can command the robot's navigation.

#### Acceptance Criteria

1. WHEN the delivery state machine requests navigation to a destination THEN the system SHALL send a `NavigateToPose` action goal to the robot via rosbridge WebSocket.
2. WHEN a Nav2 goal is sent THEN the system SHALL track its lifecycle: `PENDING → ACTIVE → SUCCEEDED | FAILED | CANCELLED`.
3. WHEN a Nav2 goal succeeds THEN the system SHALL notify the delivery state machine to advance its state.
4. WHEN a Nav2 goal fails THEN the system SHALL notify the delivery state machine, log the failure reason, and trigger recovery or `EMERGENCY_STOP`.
5. WHEN a cancellation is requested (from web app or safety manager) THEN the system SHALL send a cancel command to Nav2 via rosbridge and transition goal status to `CANCELLED`.
6. WHEN a Nav2 goal exceeds the configured timeout (default 120s) THEN the system SHALL cancel the goal and trigger the error recovery flow.
7. WHEN the rosbridge WebSocket connection is lost while a goal is active THEN the system SHALL mark the goal as `FAILED` and trigger `EMERGENCY_STOP`.
8. WHEN a Nav2 result is received THEN the system SHALL record the final pose, result code, and failure reason (if any).

---

### Requirement 7 — Manual ↔ Autonomous Safety Manager (Module 6)

**User Story:** As an ADMIN, I want the backend to enforce strict safety invariants on robot control modes, so that conflicting commands never reach the robot and unsafe states are prevented.

#### Acceptance Criteria

1. WHEN the system is running THEN only one control mode SHALL be active at any time (`MANUAL` xor `AUTONOMOUS` xor `STOPPED`).
2. WHEN an ADMIN requests a mode switch THEN the system SHALL require an explicit acknowledgment payload before executing the switch.
3. WHEN `AUTONOMOUS` mode is active THEN the system SHALL reject all manual velocity or direct command inputs with HTTP 409.
4. WHEN an ADMIN triggers `EMERGENCY_STOP` THEN the system SHALL immediately override all other modes, send a stop command to the robot, and refuse all further commands until an explicit admin reset is performed.
5. WHEN the robot's WebSocket connection drops THEN the system SHALL immediately set control mode to `STOPPED` and attempt to send a stop command via the last known connection.
6. WHEN the robot reconnects after a disconnect THEN the system SHALL require explicit mode re-selection before resuming any operation.
7. WHEN any safety event occurs THEN the system SHALL write a `CRITICAL` severity entry to the events audit log.
8. WHEN `EMERGENCY_STOP` is active THEN the system SHALL broadcast the safety state to all connected dashboard WebSocket clients immediately.
9. WHEN the safety state is `SLOW` or `REPLAN` THEN the system SHALL log the event and forward the constraint to the active Nav2 goal handler.

---

### Requirement 8 — Mock / Simulation Mode (Module 7)

**User Story:** As a developer, I want a simulation mode that replaces real robot transport with mock behaviors, so that I can develop and test the full backend stack without physical hardware.

#### Acceptance Criteria

1. WHEN `SIMULATION_MODE=true` is set THEN the system SHALL activate mock transport for all robot communications without changing any business logic.
2. WHEN simulation mode is active THEN the mock Nav2 SHALL simulate `NavigateToPose` with configurable delay and configurable success rate.
3. WHEN simulation mode is active THEN the mock SLAM SHALL publish fake pose updates at a configurable Hz rate.
4. WHEN simulation mode is active THEN the mock localization SHALL follow a configurable scripted path or random walk.
5. WHEN simulation mode is active THEN the system SHALL support fault injection: `SLAM_LOST`, `NAV2_TIMEOUT`, `EMERGENCY_STOP`.
6. WHEN mock events are generated THEN they SHALL pass through the real state machine and be persisted to the real database — no bypass of business logic.
7. WHEN `SIMULATION_MODE=false` THEN the system SHALL use the real rosbridge WebSocket transport with zero code path differences in business logic.
8. WHEN simulation mode is toggled THEN the system SHALL log the mode change as an audit event.

---

### Requirement 9 — Database Schema (Module 8)

**User Story:** As a backend system, I want a well-defined relational schema that persists all robot, user, session, delivery, and audit data, so that the system is fully recoverable and auditable at any point.

#### Acceptance Criteria

1. WHEN a robot record is created THEN the system SHALL store: id, name, status, last_seen, firmware_version, battery_level.
2. WHEN a user record is created THEN the system SHALL store: id, role (ADMIN|USER), email, password_hash, is_active, created_at.
3. WHEN a mapping session is created THEN the system SHALL store: id, robot_id, status, elapsed_ms, pose_update_count, last_pose_json, slam_status, map_data_ref, created_at, finished_at.
4. WHEN a destination is created THEN the system SHALL store: id, name, map_id, x, y, theta, is_home (boolean), created_at, updated_at.
5. WHEN a delivery is created THEN the system SHALL store: id, robot_id, destination_id, requester_id, status, state_history_json, created_at, delivered_at.
6. WHEN any system event occurs THEN the system SHALL append to the events table: id, robot_id (nullable), user_id (nullable), type, payload_json, severity (INFO|WARN|ERROR|CRITICAL), created_at — this table is append-only and SHALL NOT support update or delete operations.
7. WHEN the database is initialized THEN the system SHALL apply all schema migrations via a versioned migration tool (e.g., Alembic).
8. WHEN a foreign key relationship is referenced THEN the system SHALL enforce referential integrity at the database level.
9. WHEN a soft-deleted user is queried from a delivery record THEN the system SHALL still resolve the user reference without error.
10. WHEN the events table is queried by an ADMIN THEN the system SHALL support filtering by severity, type, robot_id, user_id, and date range.
