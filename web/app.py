"""Remote-driving top-layer server (application factory).

Run from the repo root:

    python -m web.app [--config config.yaml] [--mock] [--no-camera]
                      [--host H] [--port P] [--debug]

Everything pluggable (simulator, control backend, CV pipeline) is loaded from
config; if a plugin can't be loaded the server degrades to an in-repo mock
rather than crashing. See ``config.example.yaml`` and the README.
"""
from __future__ import annotations

import functools
import logging
import os
import secrets
import signal
import sys

from flask import Flask, jsonify, render_template, request
from flask_socketio import SocketIO, emit

from web.config import load_config
from web.hardware import ArduinoManager
from web.interfaces import ControlBackend, CVPipeline, SimulatorInterface
from web.plugins import load_plugin
from web.safety import SafetyMonitor, sanitize_controls
from web.state import AppState
from web.video.camera import camera_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Async mode is load-bearing: the watchdog thread, the WebRTC asyncio bridge,
# and the camera thread all assume real OS threads. Do not switch to eventlet
# or gevent without revisiting all three.
ASYNC_MODE = "threading"


class AppContext:
    """Bundle of shared services handlers close over (no module globals)."""

    def __init__(self, config, socketio, state, arduino_manager,
                 simulator, control_backend, cv_pipeline, plugin_statuses):
        self.config = config
        self.socketio = socketio
        self.state = state
        self.arduino_manager = arduino_manager
        self.simulator = simulator
        self.control_backend = control_backend
        self.cv_pipeline = cv_pipeline
        self.plugin_statuses = plugin_statuses
        self.safety = None    # set in Phase 3
        self.webrtc = None    # set in Phase 4

    def append_log(self, message: str):
        self.socketio.emit("log_message", {"message": message})


def _load_plugins(config, socketio):
    """Load the three plugins; return (instances..., status list)."""
    from web.config import MOCK_CONTROL, MOCK_PIPELINE, MOCK_SIMULATOR

    simulator, s1 = load_plugin(
        "simulator", config["plugins"]["simulator"], SimulatorInterface,
        config.get("simulator", {}), MOCK_SIMULATOR,
    )
    control_backend, s2 = load_plugin(
        "control_backend", config["plugins"]["control_backend"], ControlBackend,
        config.get("control_backend", {}), MOCK_CONTROL,
    )
    cv_pipeline, s3 = load_plugin(
        "cv_pipeline", config["plugins"]["cv_pipeline"], CVPipeline,
        config.get("cv_pipeline", {}), MOCK_PIPELINE,
    )
    return simulator, control_backend, cv_pipeline, [s1, s2, s3]


def create_app(config: dict):
    """Build and wire the Flask app, SocketIO server, and AppContext."""
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

    cors = config["server"].get("cors_origins") or None
    socketio = SocketIO(app, cors_allowed_origins=cors, async_mode=ASYNC_MODE)
    assert socketio.async_mode == ASYNC_MODE, (
        f"SocketIO async_mode must be {ASYNC_MODE!r}, got {socketio.async_mode!r}"
    )

    state = AppState()
    simulator, control_backend, cv_pipeline, statuses = _load_plugins(config, socketio)
    control_backend.initialize_controllers()

    arduino_manager = ArduinoManager(
        socketio=socketio,
        mock=config.get("hardware", {}).get("mock", False),
        baud_rate=config.get("hardware", {}).get("baud_rate", 115200),
    )

    ctx = AppContext(config, socketio, state, arduino_manager,
                     simulator, control_backend, cv_pipeline, statuses)

    ctx.safety = SafetyMonitor(
        state, socketio,
        apply_failsafe=lambda: _apply_failsafe(ctx),
        cfg=config["safety"],
    )

    if config["video"].get("webrtc", True):
        try:
            from web.video.webrtc import WebRTCManager, register_signaling
            ctx.webrtc = WebRTCManager(socketio)
            register_signaling(socketio, ctx)
            logger.info("WebRTC enabled (aiortc)")
        except Exception as e:  # noqa: BLE001 - missing aiortc/av -> base64 only
            logger.warning("WebRTC unavailable (%s); using base64 fallback", e)
            ctx.webrtc = None

    _register_routes(app, ctx)
    _register_socketio(socketio, ctx)
    return app, socketio, ctx


def _fan_out(ctx, controls, raw_data=None):
    """Send an accepted control dict to hardware, simulator, control backend."""
    command = (
        f"S{controls['steering']},B{controls['brake']},A{controls['accelerator']}"
    )
    ctx.arduino_manager.send_command_all(command)
    raw_data = raw_data if raw_data is not None else controls
    if "steering" in raw_data:
        ctx.arduino_manager.send_command_by_role(
            "steering", f"STEER:{controls['steering']}")
    if "brake" in raw_data:
        ctx.arduino_manager.send_command_by_role(
            "motor", f"BRAKE:{controls['brake']}")
    if "accelerator" in raw_data:
        ctx.arduino_manager.send_command_by_role(
            "motor", f"ACCEL:{controls['accelerator']}")

    ctx.control_backend.send_controls(controls)

    if ctx.state.sim_connected and ctx.simulator.is_simulation_running():
        ctx.simulator.set_control_commands(
            controls["steering"],
            controls["accelerator"] / 100.0,
            controls["brake"] / 100.0,
        )


def _apply_failsafe(ctx):
    """Zero throttle + full brake, pushed through the normal fan-out."""
    controls = ctx.state.update_controls({
        "accelerator": 0,
        "brake": ctx.config["safety"].get("failsafe_brake", 100),
    })
    _fan_out(ctx, controls, raw_data={"brake": True, "accelerator": True})
    return controls


# --------------------------------------------------------------------------
# HTTP routes
# --------------------------------------------------------------------------
def _register_routes(app, ctx):
    sim = ctx.simulator

    def _operator_ok() -> bool:
        """True if no operator token is configured (dev), or the request carries
        the matching ``X-Operator-Token`` header (public deployment)."""
        token = ctx.config["server"].get("operator_token")
        if not token:
            return True
        return request.headers.get("X-Operator-Token") == token

    def operator_required(fn):
        """Guard a mutating route behind the operator token when one is set."""
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            if not _operator_ok():
                return jsonify({"error": "operator token required"}), 403
            return fn(*args, **kwargs)
        return wrapper

    @app.route("/")
    def index():
        return render_template("index.html")

    @app.route("/control")
    def control():
        return render_template("control.html")

    # -- framework introspection ------------------------------------------
    @app.route("/api/system/status", methods=["GET"])
    def system_status():
        return jsonify({
            "plugins": [s.as_dict() for s in ctx.plugin_statuses],
            "mock": ctx.config.get("_mock", False),
        })

    @app.route("/api/config/client", methods=["GET"])
    def client_config():
        safety = ctx.config["safety"]
        return jsonify({
            "heartbeat_interval_ms": safety["heartbeat_interval_ms"],
            "steering_limits": safety["steering_limits"],
            "webrtc": ctx.config["video"]["webrtc"],
            "driver_policy": safety["driver_policy"],
        })

    # -- emergency stop (works without a WebSocket, e.g. curl from the pit) --
    @app.route("/api/estop", methods=["POST"])
    @operator_required
    def api_estop():
        ctx.safety.engage_estop("rest_api")
        return jsonify({"latched": True})

    @app.route("/api/estop/reset", methods=["POST"])
    @operator_required
    def api_estop_reset():
        ctx.safety.reset_estop()
        return jsonify({"latched": False})

    # -- simulator (kept on the /api/ipg/* + ipg_* wire names) ------------
    @app.route("/api/ipg/status", methods=["GET"])
    def ipg_status():
        return jsonify({
            "connected": sim.is_connected(),
            "simulation_running": sim.is_simulation_running(),
            "camera_enabled": ctx.state.use_sim_camera,
            "radar_enabled": ctx.state.use_sim_radar,
        })

    @app.route("/api/ipg/connect", methods=["POST"])
    @operator_required
    def ipg_connect():
        data = request.json or {}
        sim.ip = data.get("ip", sim.ip)
        sim.port = data.get("port", sim.port)
        logger.info("Connecting to simulator at %s:%s", sim.ip, sim.port)
        success = sim.connect()
        ctx.state.set_flag("sim_connected", success)
        if success:
            logger.info("Simulator connected; testruns: %s",
                        sim.get_available_testruns())
        return jsonify({"connected": success})

    @app.route("/api/ipg/disconnect", methods=["POST"])
    @operator_required
    def ipg_disconnect():
        sim.disconnect()
        ctx.state.set_flag("sim_connected", False)
        ctx.socketio.emit("ipg_status", {
            "connected": False, "simulation_running": False,
        })
        return jsonify({"connected": False})

    @app.route("/api/ipg/start_simulation", methods=["POST"])
    @operator_required
    def ipg_start_simulation():
        if not ctx.state.sim_connected:
            return jsonify({"success": False, "error": "Not connected"})
        testrun = (request.json or {}).get("testrun")
        success = sim.start_simulation(testrun)
        ctx.socketio.emit("ipg_status", {
            "connected": True, "simulation_running": success,
        })
        return jsonify({"success": success})

    @app.route("/api/ipg/stop_simulation", methods=["POST"])
    @operator_required
    def ipg_stop_simulation():
        if not ctx.state.sim_connected:
            return jsonify({"success": False, "error": "Not connected"})
        success = sim.stop_simulation()
        ctx.socketio.emit("ipg_status", {
            "connected": True, "simulation_running": False,
        })
        return jsonify({"success": success})

    @app.route("/api/ipg/get_testruns", methods=["GET"])
    def ipg_get_testruns():
        if not ctx.state.sim_connected:
            return jsonify({"success": False, "error": "Not connected"})
        testruns = sim.get_available_testruns()
        ctx.socketio.emit("testruns_list", {"testruns": testruns})
        return jsonify({"success": True, "testruns": testruns})

    # -- Arduino ----------------------------------------------------------
    @app.route("/api/arduino/scan", methods=["POST"])
    @operator_required
    def arduino_scan():
        num = ctx.arduino_manager.connect_all()
        ctx.arduino_manager.start_read_thread()
        return jsonify({"success": True, "count": num})

    @app.route("/api/arduino/status", methods=["GET"])
    def arduino_status():
        connections = ctx.arduino_manager.get_status()
        return jsonify({
            "success": True, "count": len(connections),
            "connections": connections,
        })

    @app.route("/api/arduino/disconnect", methods=["POST"])
    @operator_required
    def arduino_disconnect():
        port = request.args.get("port")
        if not port:
            return jsonify({"success": False, "error": "Port required"})
        return jsonify({"success": ctx.arduino_manager.disconnect_from(port)})

    @app.route("/api/arduino/disconnect_all", methods=["POST"])
    @operator_required
    def arduino_disconnect_all():
        ctx.arduino_manager.disconnect_all()
        return jsonify({"success": True})

    @app.route("/api/arduino/assign_role", methods=["POST"])
    @operator_required
    def arduino_assign_role():
        data = request.json or {}
        port, role = data.get("port"), data.get("role")
        if not port or not role:
            return jsonify({"success": False, "error": "Port and role required"})
        if port in ctx.arduino_manager.connections:
            ctx.arduino_manager.connections[port].role = role
            logger.info("Assigned role '%s' to Arduino on %s", role, port)
            return jsonify({"success": True})
        return jsonify({"success": False, "error": f"No Arduino on {port}"})


# --------------------------------------------------------------------------
# SocketIO handlers
# --------------------------------------------------------------------------
def _register_socketio(socketio, ctx):
    state = ctx.state
    sim = ctx.simulator
    explicit_policy = ctx.config["safety"].get("driver_policy") == "explicit"

    def camera_status_payload():
        status = ctx.cv_pipeline.get_status()
        return {
            "active": state.camera_active(),
            "detection_enabled": status["object_detection_enabled"],
            "lane_detection_enabled": status["lane_detection_enabled"],
            "ipg_camera_enabled": state.use_sim_camera,
            "ipg_radar_enabled": state.use_sim_radar,
        }

    def broadcast_driver_status():
        socketio.emit("driver_status", {"driver_present": state.has_driver()})

    def send_you_are_driver(sid):
        emit("driver_status_self", {"you_are_driver": state.is_driver(sid)})

    @socketio.on("connect")
    def handle_connect():
        emit("control_update", state.get_controls())
        emit("camera_status", camera_status_payload())
        emit("ipg_status", {
            "connected": state.sim_connected,
            "simulation_running": (
                sim.is_simulation_running() if state.sim_connected else False
            ),
        })
        emit("estop_status", {"latched": state.is_estopped()})
        emit("driver_status", {"driver_present": state.has_driver()})
        send_you_are_driver(request.sid)
        count = state.add_client()
        socketio.emit("spectator_count", {"count": count})
        logger.info("Client connected: %s (%d online)", request.sid, count)
        ctx.append_log("WebSocket connected")

    @socketio.on("disconnect")
    def handle_disconnect():
        sid = request.sid
        if ctx.webrtc is not None:
            ctx.webrtc.drop_client(sid)
        if state.release_control(sid):
            logger.info("Driver %s disconnected -> fail-safe", sid)
            ctx.safety.trip("driver_disconnected")
            broadcast_driver_status()
        count = state.remove_client()
        socketio.emit("spectator_count", {"count": count})

    @socketio.on("take_control")
    def handle_take_control():
        sid = request.sid
        if state.take_control_if_free(sid):
            ctx.safety.feed()  # arm watchdog from now
            broadcast_driver_status()
            send_you_are_driver(sid)
            ctx.append_log("Driver control taken")
        else:
            emit("control_denied", {"reason": "another_driver"})

    @socketio.on("release_control")
    def handle_release_control():
        if state.release_control(request.sid):
            broadcast_driver_status()
            send_you_are_driver(request.sid)
            ctx.append_log("Driver control released")

    @socketio.on("control_heartbeat")
    def handle_heartbeat():
        if state.is_driver(request.sid):
            ctx.safety.feed()

    @socketio.on("emergency_stop")
    def handle_emergency_stop():
        # Only the current driver can e-stop — a spectator must not be able to
        # halt the vehicle for the whole room (public-demo griefing guard).
        if not state.is_driver(request.sid):
            emit("control_denied", {"reason": "not_driver"})
            return
        ctx.safety.engage_estop(f"client:{request.sid}")

    @socketio.on("estop_reset")
    def handle_estop_reset():
        if not state.is_driver(request.sid):
            emit("control_denied", {"reason": "not_driver"})
            return
        ctx.safety.reset_estop()

    @socketio.on("control_change")
    def handle_control_change(data):
        sid = request.sid

        # First-come policy: an unclaimed slot is taken by the first commander.
        if not state.has_driver() and not explicit_policy:
            state.take_control_if_free(sid)
            broadcast_driver_status()
            send_you_are_driver(sid)

        if not state.is_driver(sid):
            emit("control_denied", {"reason": "not_driver"})
            return
        if state.is_estopped():
            emit("control_denied", {"reason": "estop"})
            return

        clean, rejected = sanitize_controls(data, ctx.config["safety"])
        if rejected:
            logger.warning("Rejected control fields %s from %s", rejected, sid)
            emit("control_denied", {"reason": "invalid_fields", "fields": rejected})

        mode = clean.pop("control_mode", None)
        controls = state.update_controls(clean)
        ctx.safety.feed()

        emit("control_update", controls, broadcast=True)
        emit("command_update", clean, broadcast=True)

        if mode is not None:
            logger.info("Control mode change: %s", mode)
            ctx.control_backend.set_mode(mode)
            ctx.append_log(f"Control mode: {mode}")

        _fan_out(ctx, controls, raw_data=clean)

    @socketio.on("camera_control")
    def handle_camera_control(data):
        # Camera start/stop + detection toggles affect every viewer, so restrict
        # to the driver (a spectator can't kill the feed for the room).
        if not state.is_driver(request.sid):
            emit("control_denied", {"reason": "not_driver"})
            return
        action = data.get("action")
        if action == "start":
            if state.start_camera(lambda: camera_loop(ctx)):
                logger.info("Starting camera")
                ctx.append_log("Camera started")
        elif action == "stop":
            if state.stop_camera():
                logger.info("Stopping camera")
                ctx.append_log("Camera stopped")
        elif action == "toggle_detection":
            enabled = not ctx.cv_pipeline.object_detection_enabled
            ctx.cv_pipeline.set_object_detection(enabled)
            ctx.append_log(f"Object detection {'enabled' if enabled else 'disabled'}")
        elif action == "toggle_lane_detection":
            enabled = not ctx.cv_pipeline.lane_detection_enabled
            ctx.cv_pipeline.set_lane_detection(enabled)
            ctx.append_log(f"Lane detection {'enabled' if enabled else 'disabled'}")
        elif action == "toggle_ipg_camera":
            val = state.toggle_flag("use_sim_camera")
            ctx.append_log(f"Sim camera {'enabled' if val else 'disabled'}")
        elif action == "toggle_ipg_radar":
            val = state.toggle_flag("use_sim_radar")
            ctx.append_log(f"Sim radar {'enabled' if val else 'disabled'}")

        emit("camera_status", camera_status_payload())

    @socketio.on("log_message")
    def handle_log_message(data):
        message = data.get("message", "")
        if message:
            ctx.append_log(message)

    @socketio.on("get_system_state")
    def handle_get_system_state():
        emit("control_update", state.get_controls())
        if state.sim_connected:
            emit("ipg_vehicle_state", sim.get_vehicle_state())
        logger.info("System state requested")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def main(argv=None):
    config = load_config(argv)
    logger.info("Starting server (mock=%s)...", config.get("_mock", False))
    app, socketio, ctx = create_app(config)

    def signal_handler(sig, frame):
        logger.info("Ctrl+C detected, shutting down...")
        ctx.state.camera_stop.set()
        ctx.arduino_manager.disconnect_all()
        if ctx.state.sim_connected:
            ctx.simulator.disconnect()
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)

    ctx.safety.start()

    # Auto-connect any attached Arduinos.
    if config.get("hardware", {}).get("arduino_enabled", True):
        count = ctx.arduino_manager.connect_all()
        logger.info("Found %d Arduino device(s)", count)
        if count > 0:
            ctx.arduino_manager.start_read_thread()

    # Demo convenience: auto-connect + start the (mock) simulator so the camera
    # feed is live on page load — no manual "Connect IPG -> Start Sim".
    if config["simulator"].get("auto_start"):
        logger.info("Auto-starting simulator (demo mode)")
        if ctx.simulator.connect():
            ctx.state.set_flag("sim_connected", True)
            ctx.simulator.start_simulation()
            ctx.state.set_flag("use_sim_camera", True)
            ctx.state.set_flag("use_sim_radar", True)
        else:
            logger.warning("Simulator auto-start: connect() failed")

    if config["camera"].get("enabled", True):
        logger.info("Starting camera thread...")
        ctx.state.start_camera(lambda: camera_loop(ctx))
    else:
        logger.info("Camera disabled")

    host = config["server"]["host"]
    port = config["server"]["port"]
    debug = config["server"].get("debug", False)
    logger.info("Serving on http://%s:%d", host, port)
    try:
        socketio.run(app, host=host, port=port, debug=debug, use_reloader=False,
                     allow_unsafe_werkzeug=True)
    except (KeyboardInterrupt, SystemExit):
        logger.info("Server interrupted")


if __name__ == "__main__":
    main()
