"""SMART-MATE rover console: URL guard, telemetry mapping, ESP32 client, and the /rover API (no DB, no real rover)."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.dependencies import get_current_user
from app.db.models import UserRole
from app.db.session import get_db
from app.rover import router as rover_router_module
from app.rover.client import RoverClient, RoverUnavailable, validate_base_url
from app.rover.service import rover_runtime
from app.rover.telemetry import OPERATOR_ACTIONS, normalize, redact_for_viewer

STATUS = {"state": "MANUAL", "raw": "MANUAL", "mode": "MANUAL", "f": 88.0, "s": 120.0, "th": 22, "spd": 170,
          "x": 150.0, "y": -50.0, "h": 90.0, "blk": False, "q": {"cam": True, "room": 101, "age": 2},
          "d": {"active": True, "otp": "483920", "token": "tok123", "managed": False}, "dests": [], "log": []}


# ------------------------------------------------------------------------------------- URL guard
@pytest.mark.parametrize("url,expected", [
    ("http://192.168.4.1", "http://192.168.4.1"),
    ("http://192.168.4.1/", "http://192.168.4.1"),
    ("http://10.0.0.5:8080", "http://10.0.0.5:8080"),
    ("http://127.0.0.1:18080", "http://127.0.0.1:18080"),
    ("http://smartmate.local", "http://smartmate.local"),
])
def test_validate_base_url_accepts_lan(url, expected):
    assert validate_base_url(url) == expected


@pytest.mark.parametrize("url", [
    "http://8.8.8.8", "http://example.com", "ftp://192.168.4.1", "http://192.168.4.1/api/status",
    "http://user:pw@192.168.4.1", "http://192.168.4.1?x=1", "http://0.0.0.0", "javascript:alert(1)", "",
])
def test_validate_base_url_rejects_everything_else(url):
    with pytest.raises(ValueError):
        validate_base_url(url)


# ------------------------------------------------------------------------------------- telemetry
def test_normalize_units_and_modes():
    n = normalize(STATUS)
    assert n["mode"] == "MANUAL" and n["safety_state"] == "SAFE"
    assert n["pose"] == pytest.approx({"x": 1.5, "y": -0.5, "theta": 1.5707963})
    assert n["ultrasonic"] == [0.88, 1.2]
    assert "battery_level" not in n                       # the firmware has no battery gauge
    assert n["source"] == "esp32-lan" and n["pose_frame"] == "run_relative_dead_reckoning"


@pytest.mark.parametrize("raw,mode,safety", [
    ({"state": "IDLE"}, "STOPPED", "SAFE"),
    ({"state": "PLAYING", "raw": "PLAYING"}, "AUTONOMOUS", "SAFE"),
    ({"state": "AVOIDING", "raw": "DELIVERY"}, "AUTONOMOUS", "REPLAN"),
    ({"state": "WAITING"}, "STOPPED", "SAFE"),
    ({"state": "ESTOP", "raw": "ESTOP"}, "STOPPED", "EMERGENCY_STOP"),
    ({"state": "MANUAL", "f": 10, "s": 90, "th": 22}, "MANUAL", "SLOW"),
    ({"state": "AUTO", "blk": True}, "AUTONOMOUS", "REPLAN"),
])
def test_mode_and_safety_mapping(raw, mode, safety):
    n = normalize(raw)
    assert (n["mode"], n["safety_state"]) == (mode, safety)


def test_normalize_survives_garbage():
    n = normalize({"state": "IDLE", "x": "nan", "h": None, "f": "abc"})
    assert n["pose"] == {"x": 0.0, "y": 0.0, "theta": 0.0} and n["ultrasonic"] == [9.99, 9.99]


def test_redaction_hides_receiver_code_from_non_admins():
    assert redact_for_viewer(STATUS, is_admin=True)["d"]["otp"] == "483920"
    v = redact_for_viewer(STATUS, is_admin=False)
    assert v["d"]["otp"] == "" and v["d"]["token"] == ""
    assert STATUS["d"]["otp"] == "483920"                 # input untouched


def test_confirm_is_not_an_operator_action():
    assert "confirm" not in OPERATOR_ACTIONS
    assert {"estop", "reset", "record", "save", "replay", "delivery", "pause", "resume", "return"} <= OPERATOR_ACTIONS


# ------------------------------------------------------------------------------------- fake ESP32
class FakeRover:
    def __init__(self):
        self.calls = []
        self.status_body = STATUS
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        q = dict(request.url.params)
        self.calls.append((request.url.path, q))
        path = request.url.path
        if path == "/api/status":
            return httpx.Response(200, json=self.status_body)
        if path == "/api/drive":
            return httpx.Response(200, json={"ok": True, "msg": "ok"})
        if path == "/api/speed":
            return httpx.Response(200, json={"ok": True, "msg": "Speed " + q["v"]})
        if path == "/api/action":
            if q["name"] == "record":
                return httpx.Response(409, json={"ok": False, "msg": "Stop current operation first"})
            return httpx.Response(200, json={"ok": True, "msg": q["name"]})
        if path == "/api/map":
            return httpx.Response(200, json={"ok": True, "path": [[0, 0], [10, 0]], "cps": []})
        if path == "/api/info":
            return httpx.Response(200, json={"hw": "ABC", "fw": "2.1", "routes": []})
        if path == "/phoneframe.jpg":
            return httpx.Response(200, content=b"\xff\xd8\xff\xe0JPEGDATA")
        return httpx.Response(404)


# ------------------------------------------------------------------------------------- client
def test_client_status_and_failures():
    fake = FakeRover()
    c = RoverClient("http://192.168.4.1", transport=httpx.MockTransport(fake.handler))

    async def go():
        assert (await c.status())["state"] == "MANUAL"
        fake.down = True
        with pytest.raises(RoverUnavailable):
            await c.status()
        await c.close()
    asyncio.run(go())


def test_client_rejects_bad_replies():
    def handler(req):
        p = req.url.path
        if p == "/api/status":
            return httpx.Response(200, content=b"not json")
        if p == "/api/info":
            return httpx.Response(200, content=b"x" * (70 * 1024), headers={"content-type": "application/json"})
        if p == "/api/map":
            return httpx.Response(401)
        if p == "/phoneframe.jpg":
            return httpx.Response(200, content=b"<html>not a jpeg</html>")
        return httpx.Response(500)
    c = RoverClient("http://192.168.4.1", transport=httpx.MockTransport(handler))

    async def go():
        for coro in (c.status(), c.info(), c.route_map(0), c.phone_frame(), c.drive("F")):
            with pytest.raises(RoverUnavailable):
                await coro
        await c.close()
    asyncio.run(go())


# ------------------------------------------------------------------------------------- API
ADMIN = SimpleNamespace(id="u-admin", role=UserRole.ADMIN)
USER = SimpleNamespace(id="u-user", role=UserRole.USER)


class FakeDB:
    def __init__(self):
        self.objs = {}

    async def get(self, model, key):
        return self.objs.get((model.__name__, key))

    def add(self, obj):
        self.objs[(type(obj).__name__, getattr(obj, "robot_id", None))] = obj

    async def commit(self):
        self.commits = getattr(self, 'commits', 0) + 1

    async def delete(self, obj):
        self.objs.pop((type(obj).__name__, obj.robot_id), None)


@pytest.fixture()
def env(monkeypatch):
    fake = FakeRover()
    db = FakeDB()
    events = []
    state = {"user": ADMIN, "can_view": True}
    link = SimpleNamespace(robot_id="r1", base_url="http://192.168.4.1")

    async def fake_link(_db, robot_id):
        if robot_id != "r1":
            raise rover_router_module._err(404, "ROVER_NOT_LINKED")
        return link

    async def fake_can_view(_db, user, robot_id):
        return user.role == UserRole.ADMIN or state["can_view"]

    async def fake_log(_db, **kw):
        events.append(kw)

    client = RoverClient("http://192.168.4.1", transport=httpx.MockTransport(fake.handler))
    monkeypatch.setattr(rover_router_module, "_link", fake_link)
    monkeypatch.setattr(rover_router_module, "_can_view", fake_can_view)
    monkeypatch.setattr(rover_router_module, "log_event", fake_log)
    monkeypatch.setattr(rover_runtime, "client_for", lambda rid, url: client)
    rover_runtime._latest.clear()

    app = FastAPI()
    app.include_router(rover_router_module.router)

    async def _db():
        yield db
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    return SimpleNamespace(c=TestClient(app), fake=fake, state=state, events=events)


def test_admin_can_read_status_with_receiver_code(env):
    r = env.c.get("/rover/r1/status")
    assert r.status_code == 200
    body = r.json()
    assert body["firmware"]["d"]["otp"] == "483920"
    assert body["normalized"]["mode"] == "MANUAL" and body["link"]["state"] == "ONLINE"


def test_granted_user_reads_status_without_receiver_code(env):
    env.state["user"] = USER
    r = env.c.get("/rover/r1/status")
    assert r.status_code == 200 and r.json()["firmware"]["d"]["otp"] == ""


def test_user_without_grant_is_refused(env):
    env.state.update(user=USER, can_view=False)
    assert env.c.get("/rover/r1/status").status_code == 403


def test_user_cannot_control_even_with_a_grant(env):
    env.state["user"] = USER
    assert env.c.post("/rover/r1/drive", json={"d": "F"}).status_code == 403
    assert env.c.post("/rover/r1/speed", json={"v": 200}).status_code == 403
    assert env.c.post("/rover/r1/actions/estop", json={}).status_code == 403
    assert env.c.get("/rover/r1/camera/frame.jpg").status_code == 403
    assert not [c for c in env.fake.calls if c[0] in ("/api/drive", "/api/speed", "/api/action")]


def test_drive_speed_and_validation(env):
    assert env.c.post("/rover/r1/drive", json={"d": "F"}).json()["ok"] is True
    assert env.c.post("/rover/r1/drive", json={"d": "X"}).status_code == 422
    assert env.c.post("/rover/r1/speed", json={"v": 255}).status_code == 200
    assert env.c.post("/rover/r1/speed", json={"v": 50}).status_code == 422
    assert env.c.post("/rover/r1/speed", json={"v": 999}).status_code == 422
    assert ("/api/drive", {"d": "F"}) in env.fake.calls


def test_actions_whitelist_validation_and_audit(env):
    assert env.c.post("/rover/r1/actions/confirm", json={}).status_code == 404       # not exposed
    assert env.c.post("/rover/r1/actions/format_flash", json={}).status_code == 404
    assert env.c.post("/rover/r1/actions/select", json={}).status_code == 422        # slot required
    assert env.c.post("/rover/r1/actions/select", json={"i": 9}).status_code == 422
    assert env.c.post("/rover/r1/actions/save", json={"dest": 'Bad"Name'}).status_code == 422
    assert env.c.post("/rover/r1/actions/save", json={"dest": "x" * 15}).status_code == 422
    assert env.c.post("/rover/r1/actions/delivery", json={"ref": "a b"}).status_code == 422
    assert env.c.post("/rover/r1/actions/select", json={"i": 2}).status_code == 200
    assert env.c.post("/rover/r1/actions/save", json={"dest": "Room 101"}).status_code == 200
    assert env.c.post("/rover/r1/actions/delivery", json={"ref": "ORD-77"}).status_code == 200
    assert ("/api/action", {"name": "select", "i": "2"}) in env.fake.calls
    assert ("/api/action", {"name": "save", "dest": "Room 101"}) in env.fake.calls
    assert ("/api/action", {"name": "delivery", "ref": "ORD-77"}) in env.fake.calls
    assert [e["type"] for e in env.events] == ["rover.select", "rover.save", "rover.delivery"]


def test_estop_is_audited_as_warning_and_firmware_refusals_pass_through(env):
    assert env.c.post("/rover/r1/actions/estop", json={}).status_code == 200
    assert env.events[-1]["severity"].name == "WARN"
    r = env.c.post("/rover/r1/actions/record", json={})          # firmware answers 409
    assert r.status_code == 409 and r.json()["ok"] is False


def test_unreachable_rover_gives_503_and_unknown_link_404(env):
    env.fake.down = True
    assert env.c.get("/rover/r1/status").json()["detail"]["error"] == "ROVER_UNREACHABLE"
    assert env.c.post("/rover/r1/drive", json={"d": "S"}).status_code == 503
    assert env.c.get("/rover/nope/status").status_code == 404


def test_status_falls_back_to_cached_value_when_link_drops(env):
    assert env.c.get("/rover/r1/status").status_code == 200
    rover_runtime._latest["r1"] = (rover_runtime._latest["r1"][0], rover_runtime._latest["r1"][1] - 10)   # age it
    env.fake.down = True
    body = env.c.get("/rover/r1/status").json()
    assert body["link"]["stale"] is True and body["link"]["state"] == "OFFLINE"


def test_route_map_slot_range_and_camera(env):
    assert env.c.get("/rover/r1/routes/0/map").json()["ok"] is True
    assert env.c.get("/rover/r1/routes/7/map").status_code == 422
    r = env.c.get("/rover/r1/camera/frame.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content.startswith(b"\xff\xd8")


def test_link_management_validates_the_address(env):
    class Robot:
        name = "R"
    class DB(FakeDB):
        async def get(self, model, key):
            return Robot() if model.__name__ == "Robot" else await super().get(model, key)
    db = DB()

    async def _db_with_robot():
        yield db
    env.c.app.dependency_overrides[get_db] = _db_with_robot
    ok = env.c.put("/rover/robots/r1/link", json={"base_url": "http://192.168.4.1/"})
    assert ok.status_code == 200 and ok.json()["base_url"] == "http://192.168.4.1"
    assert db.commits == 1                                      # committed before the response, not after
    bad = env.c.put("/rover/robots/r1/link", json={"base_url": "http://evil.example.com"})
    assert bad.status_code == 422 and bad.json()["detail"]["error"] == "INVALID_ROVER_URL"
    env.state["user"] = USER
    assert env.c.put("/rover/robots/r1/link", json={"base_url": "http://192.168.4.1"}).status_code == 403


def test_every_rover_route_requires_authentication():
    from app.rover.router import router
    for route in router.routes:
        names = {d.call.__name__ for d in route.dependant.dependencies}
        assert names & {"get_current_user", "_check", "viewer_client", "admin_client"}, route.path
