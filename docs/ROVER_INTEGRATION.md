# Rover integration — how the backend drives the ESP32

The rover is one physical ESP32 (`SMART-MATE` hotspot, `http://192.168.4.1`).
It is **open loop**: it replays a saved, timed route. It has no encoders, no
IMU, no battery sensor and no camera in this build.

The backend owns authentication, delivery state, audited commands, and route
sync. The Android app talks to the backend for those operations. Its native 3D
twin makes read-only requests to `/api/status` and `/api/map?i=` directly when
the phone is on the rover's Wi-Fi.

## The pieces

| Piece | File | What it does |
|---|---|---|
| HTTP client | `app/robot/client.py` | The only place that speaks the firmware API. Everything fails soft (`RobotUnavailable`). |
| Route bridge | `app/robot/bridge.py` | Implements the Nav2 bridge interface with the firmware's `select` + `delivery` actions. |
| Route sync | `app/robot/routes.py` | Turns `/api/info` into one `Destination` row per saved route slot. |
| Telemetry poller | `app/robot/telemetry.py` | Polls `/api/status` every `TELEMETRY_POLL_MS` and advances the delivery state machine. |
| Console API | `app/robot/router.py` | `GET /robot/telemetry`, `GET /robot/routes`, `POST /robot/drive`, `POST /robot/speed`. |
| 3D console | `Frontend/web/console.html` | The firmware's own dashboard page, rewired to this backend. |

## Delivery lifecycle (ESP32)

```
IDLE  --dispatch-->  GO_TO_SOURCE  --confirm loading-->  GO_TO_DESTINATION
      --rover arrives-->  ARRIVED  --rover OTP-->  DELIVERED
      --rover returns-->  RETURN_HOME  --rover home-->  HOME --> IDLE
```

* **Dispatch** only books the pickup. It does not touch the rover.
* **Confirm loading** starts the saved route: the backend calls
  `select` with the slot and then `delivery` with the delivery id as `ref`.
* The recipient verifies the parcel with the code the **rover** shows. The
  backend sees `d.verified` in the next poll and records the delivery as
  `rover_otp`. The app must never claim it saw a QR code.
* The rover returns home on its own; the poller follows it home.

## What the backend reports, and what it does not

Reported: state, mode, front and side distance, obstacle threshold, pose
(dead reckoning), saved routes, delivery block, QR checkpoint room, counters,
uptime, free heap.

Never reported by this backend: battery level (no sensor), encoder position,
verified physical safety, camera-based delivery proof, or a confirmed motor
stop. The firmware repository has an optional ESP32-CAM sketch, but camera
presence and operation are not assumed by this delivery integration.
`physical_execution_confirmed` is always `false`.

## The 3D console

The firmware serves a dashboard with a CSS-3D rover twin. That page is copied
out of the firmware **read only** into `Frontend/web/firmware/` and rebuilt by
`Frontend/web/build_console.py`, which rewires only the API layer:

| Firmware | Console |
|---|---|
| `GET /api/status` | `GET /robot/telemetry` |
| `GET /api/drive?d=F` | `POST /robot/drive {"direction": "F"}` |
| `GET /api/speed?v=170` | `POST /robot/speed {"value": 170}` |
| `GET /api/action?name=estop` | `POST /robot/emergency-stop` |

The backend serves the page at `GET /console/console.html`, so the laptop
browser can show the same console. The Android app also has a **native**
3D rover twin (Compose `Canvas`) on the Dashboard and in the Rover Console
screen. The native twin reads the rover's own endpoints (`/api/status`,
`/api/map?i=`) directly from the phone when the phone is on the rover's
network, and falls back to backend telemetry when it is not. Drive/E-stop/
dispatch/route sync still go through the backend for audit.

## Demo connection paths

Two supported demo paths (both local-only):

1. **Live rover (Wi-Fi, SMART-MATE):** connect the laptop and phone to the
   rover's `SMART-MATE` access point. The backend talks to the rover at
   `ROBOT_BASE_URL=http://192.168.4.1`. Reserve `192.168.4.2` for the laptop,
   run the backend with local HTTPS, install its development CA certificate on
   the phone, then set the app endpoint to `https://192.168.4.2:8021`. `GET
   /network` reports URLs using the listener's scheme. The app's native twin
   reads the rover directly at `http://192.168.4.1`.
2. **Lab / USB tunnel:** connect the phone by USB, run
   `adb reverse tcp:8021 tcp:8021`, and set the app endpoint to
   `http://127.0.0.1:8021`. For fake-rover tests, set
   `ROBOT_BASE_URL=http://127.0.0.1:18080`.

### Local HTTPS for the Wi-Fi demo

The Android app allows cleartext only to loopback/emulator hosts. For the
laptop-on-`SMART-MATE` path, create a local certificate whose IP subjectAltName
matches the laptop address; keep the private key outside source control:

```powershell
openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 365 `
  -keyout local-dev-key.pem -out local-dev-cert.pem `
  -subj "/CN=192.168.4.2" `
  -addext "basicConstraints=critical,CA:TRUE" `
  -addext "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign,cRLSign" `
  -addext "extendedKeyUsage=serverAuth" `
  -addext "subjectAltName=IP:192.168.4.2"
```

Install `local-dev-cert.pem` on the Android phone as a user CA certificate
(Android Settings → Security → Install a certificate → CA certificate). The
debug app trusts user CAs; release builds continue to trust system CAs only.
Run the backend with TLS:

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8021 `
  --ssl-certfile local-dev-cert.pem --ssl-keyfile local-dev-key.pem
```

If the laptop receives a different AP address, update the certificate SAN,
Android debug trust host configuration, and app URL to that address. Never
commit the private key.

## Demo scripts

Run the backend first (`uvicorn app.main:app --port 8021`).

```powershell
py -3.12 scripts\smoke_test.py http://127.0.0.1:8021      # every endpoint
py -3.12 scripts\integration_test.py http://127.0.0.1:8021 # full delivery lifecycle
py -3.12 scripts\failure_modes_test.py http://127.0.0.1:8021 # e-stop, cancel, rover lost
py -3.12 scripts\check_console.py                          # the 3D console in a browser
```

`scripts/fake_rover.py` is a **test double** for the ESP32: it speaks the same
HTTP API, generates an OTP and returns home, so the whole flow can be
exercised without the hardware on the desk. It is not a navigation simulator.
