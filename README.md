# Autonomous Remote Driving System — Control Top-Layer

**A safe, pluggable web front-end and orchestration layer for remote vehicle
driving.** You bring your own control stack, simulator integration, and CV
models; this layer gives you the operator UI, real-time transport, safety
interlocks, and a clean contract to plug into.

Originally built for **BAJA SAEINDIA 2024** (runner-up, 32 teams).

> This repository is deliberately the *top layer only*. The vehicle control
> algorithms, the IPG CarMaker bridge, and the trained CV weights are **not**
> included — they are extension points you supply. Out of the box the app runs
> entirely on in-repo **mocks**, so you can `clone && run` and see a live UI
> immediately.

---

## Quickstart (mocks, no hardware, no models)

```bash
python -m venv .venv && . .venv/Scripts/activate      # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m web.app --mock
```

Open <http://127.0.0.1:5000/control>. You get a live animated mock camera
(over WebRTC), working sliders/keyboard/gamepad control, a mock simulator, and
a mock Arduino — everything wired end to end.

Run from the **repo root** and invoke as a module (`python -m web.app`), not
`python web/app.py`.

---

## Architecture

```
 Browser (control.html + control.js)
   │  Socket.IO: control_change, control_heartbeat, take_control,
   │             emergency_stop, camera_control, webrtc_offer …
   │  WebRTC:    low-latency video   ·   REST: /api/*
   ▼
 Flask-SocketIO server  (web/app.py — create_app factory, async_mode=threading)
   ├── AppState        locked shared state (web/state.py)
   ├── SafetyMonitor   clamp + watchdog + latched e-stop + single-driver (web/safety.py)
   ├── plugins         loaded by "module:Class" spec, mock fallback (web/plugins.py)
   │     ├── SimulatorInterface   ← common.ipg_interface  (you supply)
   │     ├── ControlBackend       ← common.control_arbitrator (you supply)
   │     └── CVPipeline           ← web.models.model_pipeline (optional) / mock
   ├── ArduinoManager  serial fan-out with roles (web/hardware.py)
   └── video           camera loop + WebRTC (aiortc) + base64 fallback (web/video/)
```

## Extension points (the three contracts)

Contracts are `typing.Protocol`s in `web/interfaces.py` — **structural**, so your
class just needs the right methods; it never imports from this repo. Point a
config key at `"your.module:YourClass"`; the loader instantiates it with its
config section and falls back to a mock (with a logged reason, surfaced at
`/api/system/status`) if the import fails.

```python
# common/ipg_interface.py — your simulator bridge
class IPGCarMakerInterface:
    def __init__(self, config):        # gets the `simulator:` config section
        self.ip = config["ip"]; self.port = config["port"]
    def connect(self): ...
    def is_simulation_running(self): ...
    def get_camera_frame(self):        # -> BGR ndarray or None
        ...
    def set_control_commands(self, steering, throttle, brake): ...
    # + disconnect, is_connected, start_simulation, stop_simulation,
    #   get_available_testruns, get_radar_data, get_vehicle_state
```

```python
# common/control_arbitrator.py — your actuation / mode mux
class ControlArbitrator:
    def __init__(self, config): ...
    def initialize_controllers(self): ...
    def set_mode(self, mode): ...                 # "MANUAL" | "AUTONOMOUS"
    def send_controls(self, controls): ...        # {'steering','brake','accelerator','speed_cap'}
```

```python
# any CV pipeline — process a BGR frame, return a BGR frame
class MyPipeline:
    object_detection_enabled = False
    lane_detection_enabled = False
    def process_frame(self, frame): return frame
    def set_object_detection(self, on): ...
    def set_lane_detection(self, on): ...
    def get_status(self): ...
```

Enable them in `config.yaml`:

```yaml
plugins:
  simulator:       common.ipg_interface:IPGCarMakerInterface
  control_backend: common.control_arbitrator:ControlArbitrator
  cv_pipeline:     web.models.model_pipeline:ModelPipeline   # reference impl (needs CV extras + weights)
```

The reference `web.models.model_pipeline:ModelPipeline` (YOLOv5s + YOLOPv2) ships
in-repo but needs `requirements-cv.txt` and weight files (see SETUP.md).

## Safety model

This is a vehicle-control server, so the safety layer is **server-side and not
optional**:

- **Input validation** — every command is clamped/validated on the server
  (steering ±35°, brake/accel 0–100; NaN/inf/non-numeric rejected). The client
  cannot bypass it.
- **Single-driver arbitration** — one client holds control; others are view-only
  until they take it. `driver_policy: first_come` (default) or `explicit`.
- **Command watchdog (deadman)** — the driver's browser sends a heartbeat every
  `heartbeat_interval_ms`; if none arrives within `watchdog_timeout_ms` (tab
  frozen, network dropped, driver disconnected) the server applies fail-safe
  (zero throttle, full brake). A fresh valid command clears it.
- **Latched emergency stop** — `emergency_stop` (button/`G` key) **or**
  `POST /api/estop` (works with no browser, e.g. `curl` from a pit laptop)
  latches the vehicle stopped until an explicit reset.

### No authentication — network isolation instead

There is **no login**. Deploy only on a **trusted/isolated network**. The default
bind is `127.0.0.1`; expose it with `--host 0.0.0.0` (or `server.host`) and an
explicit `server.cors_origins` allow-list only on a network you control.

## Video

Real **WebRTC** (aiortc) for low-latency video, negotiated over the existing
Socket.IO connection. If negotiation fails (missing `av`/`aiortc`, browser/
firewall issues) the client automatically falls back to base64-over-Socket.IO —
degraded latency, but always a picture. While WebRTC is up, the server skips
base64 encoding entirely.

## Configuration

Precedence: **CLI flags > env vars (`RDS_SERVER__PORT=6000`) > `config.yaml` >
built-in defaults.** Copy `config.example.yaml` → `config.yaml` (gitignored) and
edit. Every key has a default, so `config.yaml` is optional. Path keys
(`cv_pipeline.*_weights`, `simulator.project_dir`) resolve relative to the repo
root. CLI: `--config --host --port --mock --no-camera --debug`.

## Controls

Web sliders, Logitech wheel / Xbox controller (gamepad API), touch, and keyboard:

```
W/S accelerator · A/D steering · Space brake · G emergency stop
C toggle camera · L lane detection · P take/release driver control
```

## Project layout

```
web/
  app.py           create_app() factory, routes, Socket.IO handlers, main()
  config.py        layered config loader
  interfaces.py    the three Protocol contracts
  plugins.py       "module:Class" loader with mock fallback
  state.py         AppState (locked shared state)
  safety.py        sanitize_controls + SafetyMonitor
  hardware.py      Arduino serial layer (+ MockSerial)
  video/           camera loop, radar overlay, WebRTC (aiortc)
  mocks/           MockSimulator / LoggingControlBackend / PassthroughPipeline
  models/          reference CV pipeline (YOLOv5s + YOLOPv2) — optional
  templates/, static/   operator UI
tests/             config / safety / app smoke tests  (pytest)
web/CameraFramePublisher.py   standalone ROS2 RSDS→Image node (extra; needs ROS2)
```

## Tests

```bash
pip install -r requirements.txt
python -m pytest tests/
```

## License

MIT.
