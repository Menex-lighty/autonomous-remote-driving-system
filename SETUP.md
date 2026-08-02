# Setup

## 1. Prerequisites

- Python 3.8–3.10 (the optional CV extras pin an older torch; the core layer
  works on newer Pythons too).
- A modern browser (Chrome/Edge/Firefox) for the WebRTC video path.
- Optional: a webcam, Arduino board(s), IPG CarMaker — none required for the
  mock quickstart.

## 2. Install (core / mocks)

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# bash:
# . .venv/bin/activate

pip install -r requirements.txt
python -m web.app --mock
```

Open <http://127.0.0.1:5000/control>. This runs entirely on mocks — animated
camera, mock simulator, mock Arduino — with the full safety layer active.

> Run from the **repo root** as a module (`python -m web.app`). CLI flags:
> `--config PATH --host H --port P --mock --no-camera --debug`.

## 3. Configuration

```bash
cp config.example.yaml config.yaml   # gitignored; edit to taste
```

Override precedence: CLI > env (`RDS_SERVER__PORT=6000`) > `config.yaml` >
defaults. See `config.example.yaml` for every key with comments. `SECRET_KEY`
is read from the environment; if unset a random one is generated per run.

## 4. Plug in your own components

The framework loads three plugins by `"module:Class"` spec (see the contracts in
`web/interfaces.py` and the examples in the README). Implement them (typically in
a `common/` package you add to the repo root or your `PYTHONPATH`) and point the
config at them:

```yaml
plugins:
  simulator:       common.ipg_interface:IPGCarMakerInterface
  control_backend: common.control_arbitrator:ControlArbitrator
  cv_pipeline:     web.models.model_pipeline:ModelPipeline
simulator:
  project_dir: "C:/IPG/carmaker/win64-14.0.1/Examples"
  ip: 127.0.0.1
  port: 2210
```

If a plugin fails to import/construct, the server **logs the reason and falls
back to the mock** instead of crashing — check `GET /api/system/status` (and the
UI banner) to see which plugins are real vs mock vs degraded.

## 5. Optional: the reference CV pipeline

The bundled `web/models/model_pipeline.py` (YOLOv5s object detection + YOLOPv2
lane/drivable-area) is optional and heavy.

```bash
pip install -r requirements-cv.txt      # pulls torch (~2 GB)
```

Weights are **not** included (contrary to older docs). Place them where config
points — by default `web/models/yolov5s.pt` and `web/models/yolopv2.pt` (paths
resolve relative to the repo root; override with `cv_pipeline.object_weights` /
`cv_pipeline.lane_weights`). Without weights the pipeline logs an error and the
mock passthrough is used, so the app still runs.

## 6. Hardware / Arduino

Set `hardware.arduino_enabled: true` (default). On start the server scans serial
ports and connects. Assign roles (`steering` / `motor` / `sensors`) from the
Arduino panel. Command format: `S<steer>,B<brake>,A<accel>` broadcast to all,
plus role-specific `STEER:` / `BRAKE:` / `ACCEL:`. Use `--mock` for a fake board.

## 7. Windows notes

- **aiortc / av wheels**: `pip install -r requirements.txt` pulls prebuilt
  `aiortc` and `av` wheels. If pip tries to *build* `av` from source, upgrade pip
  (`python -m pip install --upgrade pip`) and confirm your Python version has a
  wheel. If WebRTC still won't install, the app falls back to base64 video.
- **Firewall**: WebRTC uses UDP; Windows Defender may prompt on first run —
  allow it on your local network.

## 8. Tests

```bash
python -m pytest tests/
```

## Troubleshooting

- **Port 5000 in use**: `--port 5057`, or `netstat -ano | findstr :5000`.
- **Camera not detected**: use `--no-camera`, or set `camera.local_index` /
  connect a simulator camera.
- **"Control denied"**: you're not the current driver — click **Take Control**
  (or press `P`). Only one driver at a time.
- **Vehicle keeps braking / watchdog banner**: the driver heartbeat stopped —
  the deadman applied fail-safe. Send a fresh command; check the tab/network.
