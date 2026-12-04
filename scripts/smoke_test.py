"""End-to-end smoke test for the SMART-MATE backend.

Run the server first, then:

    py -3.12 scripts/smoke_test.py [base_url]

The script never fails hard on a missing rover: a powered-off ESP32 must
produce a clean 4xx/5xx JSON answer, never a 500 with a stack trace and never
a dead server.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8021").rstrip("/")
ROOT = Path(__file__).resolve().parents[1]

PASS: list[str] = []
FAIL: list[str] = []


def env_value(key: str, default: str) -> str:
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    return default


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(f"{name}{(' -> ' + detail) if detail else ''}")
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -> {detail}" if detail else ""))


def main() -> int:
    client = httpx.Client(base_url=BASE, timeout=15.0)

    # 1. Health -------------------------------------------------------------
    try:
        r = client.get("/health")
        check("GET /health", r.status_code == 200 and r.json().get("status") == "ok", str(r.status_code))
    except Exception as exc:  # pragma: no cover - network failure
        check("GET /health", False, repr(exc))
        return 1

    # 2. Login --------------------------------------------------------------
    email = env_value("ADMIN_EMAIL", "admin@example.com")
    password = env_value("ADMIN_PASSWORD", "change-me-admin-password")
    r = client.post("/auth/login", json={"email": email, "password": password})
    token = ""
    if r.status_code == 200:
        token = r.json().get("access_token", "")
    if not token:
        check("POST /auth/login", False, f"{r.status_code} {r.text[:160]}")
        print("Cannot continue without a session token.")
        return 1
    check("POST /auth/login", True, email)
    client.headers["Authorization"] = f"Bearer {token}"

    # 3. Identity -----------------------------------------------------------
    r = client.get("/auth/me")
    role = r.json().get("role") if r.status_code == 200 else ""
    check("GET /auth/me", r.status_code == 200 and role in ("ADMIN", "SUPER_ADMIN"), f"{r.status_code} role={role}")

    r = client.get("/auth/me/robots")
    robots = r.json() if r.status_code == 200 else []
    check("GET /auth/me/robots", r.status_code == 200, f"{r.status_code} {len(robots) if isinstance(robots, list) else robots}")

    robot_id = robots[0]["id"] if isinstance(robots, list) and robots else ""
    robot_name = robots[0].get("name", "") if robot_id else ""

    # 4. Robot administration ----------------------------------------------
    r = client.get("/admin/robots")
    check("GET /admin/robots", r.status_code == 200, str(r.status_code))

    r = client.get("/admin/groups")
    check("GET /admin/groups", r.status_code == 200, str(r.status_code))

    if robot_id:
        r = client.get(f"/admin/robots/{robot_id}/routes")
        # A powered-off rover is a clean 503, not a crash.
        check(
            "GET /admin/robots/{id}/routes",
            r.status_code in (200, 503),
            f"{r.status_code} {r.text[:120]}",
        )

    # 5. Dashboard ticket ---------------------------------------------------
    r = client.post("/dashboard/ws-ticket")
    ticket = r.json().get("ticket") if r.status_code == 200 else None
    check("POST /dashboard/ws-ticket", r.status_code == 200 and bool(ticket), str(r.status_code))

    # 6. Robot status -------------------------------------------------------
    r = client.get("/robot/status")
    body = r.json() if r.status_code == 200 else {}
    check(
        "GET /robot/status",
        r.status_code == 200 and "connection_state" in body,
        f"{r.status_code} {json.dumps(body)[:160]}",
    )

    r = client.get("/robot/safety-state")
    check("GET /robot/safety-state", r.status_code == 200, str(r.status_code))

    # 7. Destinations -------------------------------------------------------
    r = client.get("/destinations")
    destinations = r.json() if r.status_code == 200 else []
    check("GET /destinations", r.status_code == 200, str(r.status_code))

    created_destination = ""
    if robot_id:
        # Pick a route slot that is still free: a live rover may already have
        # synced its five saved routes.
        used_slots = {
            d.get("route_slot") for d in destinations if d.get("route_slot") is not None
        }
        free_slots = [slot for slot in range(5) if slot not in used_slots]
        if not free_slots:
            print("[SKIP] every route slot is already in use")
        else:
            slot = free_slots[0]
            payload = {
                "name": "Smoke Test Route",
                "robot_id": robot_id,
                "route_slot": slot,
                "x": 0.0,
                "y": 0.0,
                "theta": 0.0,
                "is_home": False,
            }
            r = client.post("/destinations", json=payload)
            created_destination = r.json().get("id", "") if r.status_code == 201 else ""
            check(
                "POST /destinations (route slot)",
                r.status_code == 201,
                f"{r.status_code} {r.text[:160]}",
            )

            # Same slot twice must be rejected, not silently duplicated.
            r = client.post("/destinations", json=payload)
            check(
                "POST /destinations (duplicate slot rejected)",
                r.status_code == 409,
                f"{r.status_code} {r.text[:120]}",
            )

    # 8. Deliveries ---------------------------------------------------------
    r = client.get("/deliveries")
    check("GET /deliveries", r.status_code == 200, str(r.status_code))

    r = client.get("/deliveries/mine")
    check("GET /deliveries/mine", r.status_code == 200, str(r.status_code))

    if robot_id and created_destination:
        r = client.post(
            "/deliveries",
            json={"robot_id": robot_id, "destination_id": created_destination},
        )
        create_status = r.status_code
        ok = create_status in (201, 409)
        check(
            "POST /deliveries (offline rover is a clean 409, not a 500)",
            ok,
            f"{create_status} {r.text[:160]}",
        )

        if create_status == 201:
            delivery_id = r.json()["id"]
            r = client.post(f"/deliveries/{delivery_id}/dispatch")
            check(
                "POST /deliveries/{id}/dispatch (unreachable rover is a clean 503)",
                r.status_code in (200, 409, 422, 503),
                f"{r.status_code} {r.text[:160]}",
            )
            r = client.post(f"/deliveries/{delivery_id}/cancel")
            check(
                "POST /deliveries/{id}/cancel",
                r.status_code in (200, 409, 422, 503),
                f"{r.status_code} {r.text[:160]}",
            )

    # 9. Audit log ----------------------------------------------------------
    r = client.get("/events")
    check("GET /events", r.status_code == 200, str(r.status_code))

    # 10. Cleanup -----------------------------------------------------------
    if created_destination:
        r = client.delete(f"/destinations/{created_destination}")
        check("DELETE /destinations/{id}", r.status_code in (200, 204), str(r.status_code))

    # 11. The server is still alive ----------------------------------------
    r = client.get("/health")
    check("GET /health after the whole run", r.status_code == 200, str(r.status_code))

    print(f"\nrobot used: {robot_name} ({robot_id})")
    print(f"passed {len(PASS)}, failed {len(FAIL)}")
    for item in FAIL:
        print("  FAILED:", item)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
