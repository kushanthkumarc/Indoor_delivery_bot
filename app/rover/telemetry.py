"""Translate the ESP32 /api/status JSON into the backend's robot telemetry vocabulary. Pure functions.

Honesty notes (the firmware is open-loop, timed and has no SLAM or battery gauge):
  * pose is dead-reckoned from the start of the current run (cm, degrees) - it is NOT a map-frame pose;
  * there is no battery value, so none is reported;
  * a disconnected ultrasonic sensor reads 999 cm ("clear") in the firmware, so SAFE here does not prove
    the path is clear.
"""
import math

AUTONOMOUS_STATES = {"PLAYING", "DELIVERY", "RETURNING", "AUTO", "AVOIDING"}
MANUAL_STATES = {"MANUAL", "RECORDING"}
# everything else (IDLE, PAUSED, WAITING, VERIFIED, HOME, ESTOP) means the rover is stationary -> STOPPED
OPERATOR_ACTIONS = frozenset({
    "estop", "reset", "cancel", "zero", "auto", "select", "delete", "record", "save",
    "replay", "delivery", "newcode", "return", "pause", "resume",
})
# `confirm` is deliberately absent: it finishes a delivery and may only follow recipient verification.


def control_mode(raw: dict) -> str:
    state = str(raw.get("state", ""))
    if state in AUTONOMOUS_STATES or str(raw.get("raw", "")) in AUTONOMOUS_STATES:
        return "AUTONOMOUS"
    if state in MANUAL_STATES:
        return "MANUAL"
    return "STOPPED"


def safety_state(raw: dict) -> str:
    state = str(raw.get("state", ""))
    if state == "ESTOP" or str(raw.get("raw", "")) == "ESTOP":
        return "EMERGENCY_STOP"
    if state == "AVOIDING" or raw.get("blk"):
        return "REPLAN"
    th = _num(raw.get("th"), 0.0)
    if th and (_num(raw.get("f"), 999.0) < th or _num(raw.get("s"), 999.0) < th):
        return "SLOW"
    return "SAFE"


def _num(value, default):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def normalize(raw: dict) -> dict:
    """Gateway-style telemetry payload (metres / radians) plus provenance flags."""
    out = {
        "mode": control_mode(raw),
        "safety_state": safety_state(raw),
        "pose": {"x": _num(raw.get("x"), 0.0) / 100.0, "y": _num(raw.get("y"), 0.0) / 100.0,
                 "theta": math.radians(_num(raw.get("h"), 0.0))},
        "ultrasonic": [_num(raw.get("f"), 999.0) / 100.0, _num(raw.get("s"), 999.0) / 100.0],
        "source": "esp32-lan",
        "pose_frame": "run_relative_dead_reckoning",
    }
    q = raw.get("q") or {}
    if isinstance(q, dict) and q.get("room", -1) is not None and q.get("room", -1) >= 0:
        out["diagnostics"] = {"last_qr_room": q["room"], "qr_age_s": q.get("age")}
    return out


def redact_for_viewer(raw: dict, *, is_admin: bool) -> dict:
    """Receiver code material is only for administrators; everyone else gets it blanked."""
    if is_admin:
        return raw
    clean = dict(raw)
    d = dict(clean.get("d") or {})
    for key in ("token", "otp"):
        if key in d:
            d[key] = ""
    clean["d"] = d
    return clean
