# SMART-MATE rover console (ESP32 over the LAN)

The backend can drive a SMART-MATE ESP32 rover directly when the backend host is on the rover's network.
The firmware is untouched: this module only calls its existing HTTP API
(`/api/status`, `/api/drive`, `/api/speed`, `/api/action`, `/api/map`, `/api/info`, `/phoneframe.jpg`).

## Enable
```
ROVER_LAN_ENABLED=true            # starts the 1 s poller (default off)
ROVER_ESP32_USER= / ROVER_ESP32_PASSWORD=   # only if the sketch has REQUIRE_LOGIN or SM_MANAGED enabled
alembic upgrade head              # adds rover_links (revision 9b4c1d7e5a20)
PUT /rover/robots/{robot_id}/link {"base_url": "http://192.168.4.1"}     # ADMIN
```
Only private / loopback / link-local IP literals and `.local` names are accepted as rover addresses.

## API (`/rover`)
| Method | Path | Who | Firmware call |
|---|---|---|---|
| GET | `/robots` | ADMIN or granted USER | - (linked robots + link state) |
| PUT/GET/DELETE | `/robots/{id}/link` | ADMIN | - |
| GET | `/{id}/status` | ADMIN or granted USER | `/api/status` (receiver code removed for USER) |
| GET | `/{id}/info`, `/{id}/routes/{0-4}/map` | ADMIN or granted USER | `/api/info`, `/api/map` |
| POST | `/{id}/drive` `{d: F\|B\|L\|R\|S}` | ADMIN | `/api/drive` |
| POST | `/{id}/speed` `{v: 100-255}` | ADMIN | `/api/speed` |
| POST | `/{id}/actions/{name}` `{i?, dest?, ref?}` | ADMIN | `/api/action` |
| GET | `/{id}/camera/frame.jpg` | ADMIN | `/phoneframe.jpg` |

Actions: `estop reset cancel zero auto select delete record save replay delivery newcode return pause resume`.
`confirm` is deliberately not exposed: it completes a delivery and must follow recipient verification.
`select` and `delete` need `i` (0-4). `dest` mirrors the firmware's name rule (letters, digits, space, `-`, `_`, max 14),
`ref` mirrors `cleanRef` (letters, digits, `-`, max 36). Everything except drive/speed is written to the `events` audit log.

## Telemetry mapping (also fed to the dashboard / robot status)
| Firmware | Backend |
|---|---|
| MANUAL, RECORDING | `MANUAL` |
| PLAYING, DELIVERY, RETURNING, AUTO, AVOIDING | `AUTONOMOUS` |
| IDLE, PAUSED, WAITING, VERIFIED, HOME, ESTOP | `STOPPED` |
| ESTOP | `EMERGENCY_STOP` |
| AVOIDING or blocked | `REPLAN` |
| front/side range below threshold | `SLOW` |
| x, y (cm), heading (deg) | pose in metres / radians, **run-relative dead reckoning, not a map frame** |
| front/side range (cm) | `ultrasonic` in metres |

No battery value exists in the firmware, so none is reported. A disconnected ultrasonic sensor reads 999 cm
("clear") in the firmware, so `SAFE` does not prove the path is clear. A dropped link stops the motors because the
firmware halts manual driving 450 ms after the last drive command; automatic runs continue by design.

## Tests
`python -m pytest tests/test_rover_console.py -q` (no database, Redis or rover needed).
