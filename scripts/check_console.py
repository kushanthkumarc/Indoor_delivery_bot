"""Open the 3D console in a real browser and report what the page does.

    py -3.12 scripts/check_console.py [console_url]
"""

from __future__ import annotations

import pathlib
import sys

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
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("console", lambda m: errors.append(f"{m.type}: {m.text}") if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)

        # Sign in with the operator account.
        signin = page.locator("#smEmail").count()
        print(f"sign-in panel      : {signin == 1}")
        if signin:
            page.fill("#smEmail", env_value("ADMIN_EMAIL", "admin@example.com"))
            page.fill("#smPass", env_value("ADMIN_PASSWORD", ""))
            page.click("button[type=submit]")
            page.wait_for_timeout(3000)
            err = page.locator("#smErr")
            if err.count():
                print(f"sign-in error      : {err.inner_text()!r}")

        # Everything before the sign-in is expected to be unauthorised.
        errors.clear()

        # The page reloads after the sign-in; wait until the rover state is in.
        try:
            page.wait_for_function(
                "typeof S !== 'undefined' && S !== null", timeout=15000
            )
        except Exception as exc:  # pragma: no cover - diagnostics only
            print(f"rover state never arrived: {exc}")

        page.wait_for_timeout(2500)

        state = page.evaluate("typeof S !== 'undefined' ? S.state : 'undefined'")
        rover_x = page.evaluate("typeof S !== 'undefined' ? S.x : 'undefined'")
        scene = page.locator("#scene").count()
        boxes = page.locator("#rover .b3").count()
        wheels = page.locator("#rover .wh").count()
        api = page.evaluate("window.SM_API_BASE")
        token = page.evaluate("window.SM_TOKEN ? 'present' : 'missing'")
        stored = page.evaluate("sessionStorage.getItem('sm_token') ? 'stored' : 'not stored'")
        live = page.evaluate(
            "fetch(window.SM_API_BASE + '/dashboard/ws-ticket', {method:'POST',"
            " headers:{'Authorization':'Bearer ' + window.SM_TOKEN}}).then(r => r.status)"
        )
        probe = page.evaluate(
            "fetch(window.SM_API_BASE + '/robot/telemetry',"
            " {headers:{'Authorization':'Bearer ' + window.SM_TOKEN}})"
            ".then(r => r.status + ' ' + JSON.stringify(r.status))"
        )

        print(f"page loaded        : {URL}")
        print(f"scene element      : {scene == 1}")
        print(f"3D rover boxes     : {boxes}")
        print(f"wheels             : {wheels}")
        print(f"rover state        : {state}")
        print(f"rover x (cm)       : {rover_x}")
        print(f"api base           : {api}")
        print(f"token              : {token}")
        print(f"token in session   : {stored}")
        print(f"ws ticket          : {live}")
        print(f"direct fetch       : {probe}")

        shot = ROOT / "scripts" / "console.png"
        page.screenshot(path=str(shot), full_page=False)
        print(f"screenshot         : {shot}")

        browser.close()

    if errors:
        print("\nconsole errors:")
        for e in errors[:20]:
            print("  " + e)
        return 1
    print("\nno console errors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
