"""Prove the 3D console animates: dispatch a delivery, then watch the rover move.

    py -3.12 scripts/check_console_motion.py [console_url]
"""

from __future__ import annotations

import pathlib
import sys
import time

import httpx
from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8021/console/console.html"
ROOT = pathlib.Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"


def env_value(key: str, default: str) -> str:
    if ENV.is_file():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    return default


def main() -> int:
    client = httpx.Client(base_url="http://127.0.0.1:8021", timeout=15)
    r = client.post(
        "/auth/login",
        json={
            "email": env_value("ADMIN_EMAIL", "admin@example.com"),
            "password": env_value("ADMIN_PASSWORD", ""),
        },
    )
    client.headers["Authorization"] = "Bearer " + r.json()["access_token"]

    status = client.get("/robot/status").json()
    robot_id = status["id"]
    client.post("/admin/robot-connection", json={"robot_ip": "127.0.0.1", "port": 18081})
    client.post(f"/admin/robots/{robot_id}/sync-routes")

    # The backend polls the rover, so give it a moment to report it online.
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if client.get("/robot/status").json().get("connection_state") == "ONLINE":
            break
        time.sleep(0.5)
    else:
        print("the rover never came online")
        return 1

    destinations = [
        d for d in client.get("/destinations").json() if d.get("route_slot") == 2
    ]
    if not destinations:
        print("no route destination for slot 2")
        return 1
    destination = destinations[0]

    # Release any delivery that still holds the robot.
    active = {
        "GO_TO_SOURCE", "AT_SOURCE", "GO_TO_DESTINATION", "ARRIVED", "DELIVERED", "RETURN_HOME",
    }
    for stale in client.get("/deliveries").json():
        if stale.get("status") in active:
            client.post(f"/deliveries/{stale['id']}/cancel")

    r = client.post(
        "/deliveries",
        json={"robot_id": robot_id, "destination_id": destination["id"]},
    )
    if r.status_code != 201:
        print(f"booking failed: {r.status_code} {r.text[:160]}")
        return 1
    delivery_id = r.json()["id"]
    client.post(f"/deliveries/{delivery_id}/dispatch")
    client.post(f"/deliveries/{delivery_id}/confirm-loading")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        if page.locator("#smEmail").count():
            page.fill("#smEmail", env_value("ADMIN_EMAIL", "admin@example.com"))
            page.fill("#smPass", env_value("ADMIN_PASSWORD", ""))
            page.click("button[type=submit]")
            page.wait_for_timeout(3000)

        samples = []
        for _ in range(10):
            try:
                samples.append(
                    page.evaluate(
                        "typeof S !== 'undefined' ? [S.x, S.y, S.state] : null"
                    )
                )
            except Exception:
                samples.append(None)
            page.wait_for_timeout(1000)

        shot = ROOT / "scripts" / "console_moving.png"
        page.screenshot(path=str(shot))
        browser.close()

    print("pose samples (x cm, y cm, state):")
    for s in samples:
        print("  ", s)

    moved = False
    for s in samples:
        if s and abs(float(s[0])) > 1.0:
            moved = True
    print(f"\nscreenshot: {shot}")
    print(f"rover moved : {moved}")
    return 0 if moved else 1


if __name__ == "__main__":
    raise SystemExit(main())
