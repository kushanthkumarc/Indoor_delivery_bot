"""Failure-mode tests: what happens when the rover misbehaves.

Each scenario starts a fresh fake rover, points the backend at it and checks
that the backend answers with a clean status code and keeps running.

    py -3.12 scripts/failure_modes_test.py [base_url]
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8021").rstrip("/")
ROVER_PORT = 18082
ROVER = f"http://127.0.0.1:{ROVER_PORT}"
ROOT = Path(__file__).resolve().parents[1]

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -> {detail}" if detail else ""))


def env_value(key: str, default: str) -> str:
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    return default


class Rover:
    """Fake rover process under test control."""

    def __init__(self, client: httpx.Client) -> None:
        self.client = client
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "scripts" / "fake_rover.py"),
                "--port",
                str(ROVER_PORT),
                "--drive-seconds",
                "2",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(40):
            try:
                if self.client.get("/api/status").status_code == 200:
                    return
            except Exception:
                time.sleep(0.25)
        raise RuntimeError("fake rover did not start")

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process = None

    def status(self) -> dict:
        try:
            return self.client.get("/api/status").json()
        except Exception:
            return {}


def main() -> int:
    client = httpx.Client(base_url=BASE, timeout=20.0)
    rover = Rover(httpx.Client(base_url=ROVER, timeout=10.0))

    email = env_value("ADMIN_EMAIL", "admin@example.com")
    password = env_value("ADMIN_PASSWORD", "change-me-admin-password")
    r = client.post("/auth/login", json={"email": email, "password": password})
    if r.status_code != 200:
        check("POST /auth/login", False, f"{r.status_code} {r.text[:160]}")
        return 1
    client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    # A delivery left over from an earlier run keeps the robot busy.
    active_states = {
        "GO_TO_SOURCE",
        "AT_SOURCE",
        "GO_TO_DESTINATION",
        "ARRIVED",
        "DELIVERED",
        "RETURN_HOME",
    }
    for stale in client.get("/deliveries").json():
        if stale.get("status") in active_states:
            client.post(f"/deliveries/{stale['id']}/cancel")
            print(f"[setup] cancelled stale delivery {stale['id']} ({stale['status']})")

    def connect_rover() -> str:
        client.post(
            "/admin/robot-connection",
            json={"robot_ip": "127.0.0.1", "port": ROVER_PORT},
        )
        deadline = time.monotonic() + 20
        robot_id = ""
        while time.monotonic() < deadline:
            resp = client.get("/robot/status")
            if resp.status_code == 200 and resp.json().get("connection_state") == "ONLINE":
                robot_id = resp.json()["id"]
                break
            time.sleep(0.4)
        client.post(f"/admin/robots/{robot_id}/sync-routes")
        return robot_id

    def route_destination(robot_id: str) -> dict:
        for destination in client.get("/destinations").json():
            if destination.get("route_slot") == 2:
                return destination
        raise RuntimeError("route destination missing")

    def book(robot_id: str, destination: dict) -> str:
        resp = client.post(
            "/deliveries",
            json={"robot_id": robot_id, "destination_id": destination["id"]},
        )
        if resp.status_code != 201:
            raise RuntimeError(f"booking failed: {resp.status_code} {resp.text[:200]}")
        return resp.json()["id"]

    def delivery(delivery_id: str) -> dict:
        return client.get(f"/deliveries/{delivery_id}").json()

    try:
        # ---------------------------------------------------------------
        # 1. Emergency stop during a delivery
        # ---------------------------------------------------------------
        rover.start()
        robot_id = connect_rover()
        destination = route_destination(robot_id)
        delivery_id = book(robot_id, destination)
        client.post(f"/deliveries/{delivery_id}/dispatch")
        client.post(f"/deliveries/{delivery_id}/confirm-loading")

        r = client.post("/robot/emergency-stop", json={"reason": "test"})
        check(
            "POST /robot/emergency-stop",
            r.status_code == 200 and r.json()["safety_state"] == "EMERGENCY_STOP",
            f"{r.status_code} {r.text[:160]}",
        )
        check(
            "rover received the E-STOP",
            rover.status().get("state") in ("E-STOP", "ESTOP"),
            str(rover.status().get("state")),
        )
        check(
            "backend never claims a physical stop",
            r.json().get("physical_execution_confirmed") is False,
            str(r.json().get("physical_execution_confirmed")),
        )

        deadline = time.monotonic() + 15
        status = ""
        while time.monotonic() < deadline:
            status = delivery(delivery_id)["status"]
            if status == "EMERGENCY_STOP":
                break
            time.sleep(0.5)
        check("delivery moves to EMERGENCY_STOP", status == "EMERGENCY_STOP", status)

        # Reset the stop: the rover must become driveable again.
        r = client.post("/robot/emergency-stop/reset")
        check("POST /robot/emergency-stop/reset", r.status_code == 200, f"{r.status_code} {r.text[:160]}")
        deadline = time.monotonic() + 10
        rover_state = ""
        while time.monotonic() < deadline:
            rover_state = str(rover.status().get("state"))
            if rover_state not in ("E-STOP", "ESTOP"):
                break
            time.sleep(0.4)
        check("rover accepted the reset", rover_state not in ("E-STOP", "ESTOP"), rover_state)
        rover.stop()

        # ---------------------------------------------------------------
        # 2. Cancel in the middle of the route
        # ---------------------------------------------------------------
        rover.start()
        robot_id = connect_rover()
        destination = route_destination(robot_id)
        delivery_id = book(robot_id, destination)
        client.post(f"/deliveries/{delivery_id}/dispatch")
        client.post(f"/deliveries/{delivery_id}/confirm-loading")

        r = client.post(f"/deliveries/{delivery_id}/cancel")
        check(
            "POST /deliveries/{id}/cancel",
            r.status_code == 200 and r.json()["status"] == "CANCELLED",
            f"{r.status_code} {r.json().get('status') if r.status_code == 200 else r.text[:160]}",
        )
        check(
            "rover stopped its route",
            rover.status().get("state") in ("IDLE", "HOME", "MANUAL"),
            str(rover.status().get("state")),
        )
        rover.stop()

        # ---------------------------------------------------------------
        # 3. The same delivery cannot be dispatched twice
        # ---------------------------------------------------------------
        rover.start()
        robot_id = connect_rover()
        destination = route_destination(robot_id)
        delivery_id = book(robot_id, destination)
        first = client.post(f"/deliveries/{delivery_id}/dispatch")
        check("first dispatch works", first.status_code == 200, str(first.status_code))
        second = client.post(f"/deliveries/{delivery_id}/dispatch")
        check(
            "second dispatch is rejected (422)",
            second.status_code == 422,
            f"{second.status_code} {second.text[:160]}",
        )
        # Release the robot so the next scenario can book a delivery.
        client.post(f"/deliveries/{delivery_id}/cancel")
        rover.stop()

        # ---------------------------------------------------------------
        # 4. The rover disappears while a delivery is waiting
        # ---------------------------------------------------------------
        rover.start()
        robot_id = connect_rover()
        destination = route_destination(robot_id)
        delivery_id = book(robot_id, destination)
        rover.stop()  # power off the rover

        r = client.post(f"/deliveries/{delivery_id}/dispatch")
        check(
            "dispatch only books the pickup (no rover contact yet)",
            r.status_code == 200 and r.json()["status"] == "GO_TO_SOURCE",
            f"{r.status_code} {r.json().get('status') if r.status_code == 200 else r.text[:160]}",
        )

        r = client.post(f"/deliveries/{delivery_id}/confirm-loading")
        check(
            "starting the route on an unreachable rover is a clean 503",
            r.status_code == 503,
            f"{r.status_code} {r.text[:160]}",
        )

        deadline = time.monotonic() + 15
        status = ""
        while time.monotonic() < deadline:
            status = delivery(delivery_id)["status"]
            if status == "GO_TO_SOURCE":
                break
            time.sleep(0.5)
        check(
            "the delivery is still booked, not silently lost",
            status == "GO_TO_SOURCE",
            status,
        )

        r = client.post(f"/deliveries/{delivery_id}/cancel")
        check(
            "the delivery can be released again",
            r.status_code == 200 and r.json()["status"] == "CANCELLED",
            f"{r.status_code} {r.json().get('status') if r.status_code == 200 else r.text[:160]}",
        )

        r = client.get("/health")
        check("GET /health after the failures", r.status_code == 200, str(r.status_code))

    finally:
        rover.stop()

    print(f"\npassed {len(PASS)}, failed {len(FAIL)}")
    for item in FAIL:
        print("  FAILED:", item)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
